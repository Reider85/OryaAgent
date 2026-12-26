"""ACP session adapter: bridge ACP sessions onto the LangGraph agent (P-30, P-44).

An ACP session is 1:1 with a checkpoint thread: the host supplies a
``cwd`` and the adapter builds the same graph the FastAPI ``/sessions``
layer builds (``app.core.agent.build_session_graph``), then translates the
normalized turn events into ACP ``session/update`` payloads.

Design invariants from the PROD prompt:

* every session gets its own immutable DFC snapshot (never the live
  ``DFC`` singleton);
* each session carries its own agent mode (``build``/``plan``/``architect``,
  P-44); switching it rebuilds the policy and graph, and read-only modes
  close the host-backed write/terminal callbacks before any permission ask;
* permission pauses are answered by the host through
  ``session/request_permission`` and are **fail-closed** — unknown,
  cancelled or timed-out answers resume with ``"deny"``;
* turn failures are surfaced as ``tool_call_update status=failed`` plus a
  textual message, never as a host error banner;
* host-provided MCP servers live in a session-local ``MCPClientFactory``
  (namespaced ``acp__<server>__<tool>``) and are closed with the session.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.acp.metrics import count_message_chunk, count_permission
from app.core.agent import (
    PendingInterrupt,
    build_session_graph,
    resolve_checkpointer,
    stream_resume,
    stream_turn,
)
from app.core.agent_modes import (
    DEFAULT_AGENT_MODE,
    agent_mode_scope,
    mode_allows_tool,
    normalize_agent_mode,
)
from app.core.graph import default_run_config
from app.core.observability.spans import timed_span
from app.core.permissions import PermissionPolicy, build_policy
from app.core.plan_events import acp_plan_entries
from app.core.workspace import open_workspace, workspace_scope
from app.mcp.bridge import build_mcp_tools
from app.mcp.mcp_client_v2 import MCPClientFactory
from app.mcp.registry import MCPServerSpec

logger = logging.getLogger(__name__)

#: Hard cap on permission rounds inside one prompt (bounded by design).
MAX_PERMISSION_ROUNDS = 32

#: How long the host may take to answer ``session/request_permission``.
PERMISSION_TIMEOUT_S = 300.0

#: ACP tool-call kinds for the built-in tools and common externals.
TOOL_KINDS: dict[str, str] = {
    "read": "read",
    "write": "edit",
    "edit": "edit",
    "bash": "execute",
    "git": "execute",
    "grep": "search",
    "glob": "search",
    "web_search": "search",
    "web_fetch": "fetch",
    "task": "think",
    "todo_write": "think",
    "todo_read": "read",
}

#: Permission option ids mapped onto the graph's resume vocabulary.
PERMISSION_OPTIONS: tuple[dict[str, str], ...] = (
    {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
    {
        "optionId": "allow_always",
        "name": "Always allow this tool",
        "kind": "allow_always",
    },
    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
)

_OPTION_DECISIONS = {
    "allow_once": "approve",
    "allow_always": "always",
    "reject_once": "deny",
    "reject_always": "deny",
}

ClientCall = Callable[..., Awaitable[Any]]


def tool_kind(tool: str) -> str:
    """Map a tool name to an ACP tool-call ``kind`` (spec-listed values)."""
    return TOOL_KINDS.get(tool, "other")


def permission_options() -> list[dict[str, str]]:
    """Return a fresh copy of the ACP permission option list."""
    return [dict(option) for option in PERMISSION_OPTIONS]


def select_permission_option(response: Any) -> str:
    """Extract the selected ``optionId`` from an ACP permission response."""
    if isinstance(response, str):
        return response
    if not isinstance(response, Mapping):
        return ""
    outcome = response.get("outcome")
    if isinstance(outcome, Mapping):
        if outcome.get("outcome") != "selected":
            return ""
        option = outcome.get("optionId")
        return str(option) if option else ""
    option = response.get("optionId")
    return str(option) if option else ""


def extract_prompt_text(blocks: Any) -> str:
    """Flatten ACP prompt content blocks (text + embedded resources)."""
    if isinstance(blocks, str):
        return blocks
    parts: list[str] = []
    for block in blocks or ():
        if isinstance(block, str):
            parts.append(block)
            continue
        if not isinstance(block, Mapping):
            continue
        if block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
        elif block.get("type") in {"resource", "embeddedResource"}:
            resource = block.get("resource")
            if isinstance(resource, Mapping) and resource.get("text"):
                parts.append(str(resource["text"]))
    return "\n".join(part for part in parts if part)


def _looks_like_error(output: str) -> bool:
    """Heuristic used to mark a streamed tool result as failed."""
    head = output.lstrip()
    return head.startswith(
        ("Error", "ToolException", "ToolError", "tool failed", "Refused")
    )


def _tool_text(result: Any) -> str:
    """Normalize a LangChain tool result into plain text."""
    content = getattr(result, "content", None)
    if isinstance(content, str):
        return content
    if content is not None:
        return str(content)
    return str(result)


def _plan_entries(planner: str, executor: str, tester: str) -> list[dict[str, str]]:
    """Build the planner/executor/tester plan entries."""
    return [
        {
            "content": "Planner: decompose the task",
            "priority": "high",
            "status": planner,
        },
        {
            "content": "Executor: apply the changes",
            "priority": "high",
            "status": executor,
        },
        {
            "content": "Tester: verify the criteria",
            "priority": "medium",
            "status": tester,
        },
    ]


def initial_plan() -> list[dict[str, str]]:
    """Plan shown when a prompt starts."""
    return _plan_entries("in_progress", "pending", "pending")


def final_plan(status: str) -> list[dict[str, str]]:
    """Terminal plan (ACP plan statuses are pending/in_progress/completed)."""
    return _plan_entries("completed", "completed", "completed")


def _host_server_spec(raw: Any) -> MCPServerSpec:
    """Convert one ACP host ``mcpServers`` entry into a P-28 spec."""
    if not isinstance(raw, Mapping):
        raise ValueError("MCP server entry must be an object")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("MCP server entry is missing a name")
    payload: dict[str, Any] = {"name": name}
    if raw.get("command"):
        payload["command"] = str(raw["command"])
        payload["args"] = [str(arg) for arg in (raw.get("args") or [])]
        payload["env"] = {str(k): str(v) for k, v in (raw.get("env") or {}).items()}
    elif raw.get("url"):
        payload["url"] = str(raw["url"])
        payload["headers"] = {
            str(k): str(v) for k, v in (raw.get("headers") or {}).items()
        }
    else:
        raise ValueError(f"MCP server {name!r} needs a command or url")
    return MCPServerSpec.model_validate(payload)


class ACPSessionAdapter:
    """One ACP session driving the shared LangGraph session runtime."""

    def __init__(
        self,
        session_id: str,
        cwd: str | Path | None,
        *,
        graph: Any = None,
        checkpointer: Any = None,
        policy: Any = None,
        client_call: ClientCall | None = None,
        agent_mode: str = DEFAULT_AGENT_MODE,
    ) -> None:
        self.session_id = session_id
        self.cwd = Path(cwd).expanduser() if cwd else Path.cwd()
        self.agent_mode = normalize_agent_mode(agent_mode)
        self._graph = graph
        self._checkpointer = checkpointer
        self._policy = policy
        self._client_call = client_call
        self._client_capabilities: dict[str, Any] = {}
        self._mcp_factory: MCPClientFactory | None = None
        self._mcp_tools: list[Any] = []
        self._tool_call_ids: dict[str, str] = {}
        self._permission_seq = 0
        self.dfc_snapshot = self._snapshot_dfc()
        self.closed = False

    @staticmethod
    def _snapshot_dfc() -> Any:
        """Freeze the session's DFC view; ``None`` before DFC startup."""
        try:
            from app.core.dfc import get_dfc

            return get_dfc().snapshot()
        except Exception:  # noqa: BLE001 - DFC is optional outside BETA
            return None

    def _current_plan_entries(self) -> list[dict[str, str]]:
        """P-34: real session plan entries from DFC, empty when no plan yet."""
        try:
            from app.core.dfc import ensure_dfc

            return acp_plan_entries(ensure_dfc().get_todos(self.session_id))
        except Exception:  # noqa: BLE001 - plan display is best-effort
            return []

    def set_client_call(self, client_call: ClientCall | None) -> None:
        """Bind the server's outbound JSON-RPC request seam."""
        self._client_call = client_call

    def set_client_capabilities(self, capabilities: Mapping[str, Any] | None) -> None:
        """Remember what the host can do (``fs`` / ``terminal`` callbacks)."""
        self._client_capabilities = (
            dict(capabilities) if isinstance(capabilities, Mapping) else {}
        )

    def _host_supports(self, *path: str) -> bool:
        """True when the host advertised the capability at ``path``."""
        current: Any = self._client_capabilities
        for key in path:
            if not isinstance(current, Mapping):
                return False
            current = current.get(key)
        return bool(current)

    def set_agent_mode(self, mode: str) -> None:
        """Switch this session's agent mode and rebuild its policy/graph (P-44).

        The permission policy axis (``strict``/``permissive``/``auto``) is
        preserved; only the read-only mode gate changes. Dropping ``_graph``
        forces the next prompt to rebuild the compiled graph with the new
        tool allowlist and prompt scope. An in-flight turn keeps the graph
        it already captured.
        """
        self.agent_mode = normalize_agent_mode(mode)
        if isinstance(self._policy, PermissionPolicy):
            rebuilt = PermissionPolicy(
                self._policy.mode, self.agent_mode, config=self._policy.config
            )
            rebuilt._session_allowed = set(self._policy._session_allowed)
            self._policy = rebuilt
        elif self._policy is None:
            self._policy = build_policy(None, agent_mode=self.agent_mode)
        self._graph = None

    def _policy_or_default(self) -> Any:
        if self._policy is None:
            self._policy = build_policy(None, agent_mode=self.agent_mode)
        return self._policy

    async def _authorize(self, tool: str, args: Mapping[str, Any]) -> None:
        """Fail-closed permission gate for host-backed write/execute callbacks.

        The P-40 read-only mode gate runs before the policy (and before any
        session/allow-list rule), so host ``fs/write_text_file`` and
        ``terminal/*`` mutations cannot bypass plan/architect mode — and do
        not even trigger a host permission prompt.
        """
        if not mode_allows_tool(self.agent_mode, tool):
            raise PermissionError(
                f"{tool} denied: agent mode {self.agent_mode} is read-only"
            )
        decision = self._policy_or_default().check({"name": tool, "args": dict(args)})
        if decision.action == "deny":
            raise PermissionError(f"{tool} denied: {decision.reason}")
        if decision.action == "ask":
            answer = await self._ask_permission(
                PendingInterrupt(tool=tool, args=dict(args), reason=decision.reason)
            )
            if answer == "deny":
                raise PermissionError(f"{tool} denied by the host")

    async def read_text_file(self, path: str) -> str:
        """Read a file through the host callback, else the local read tool."""
        if self._client_call is not None and self._host_supports("fs", "readTextFile"):
            result = await self._client_call(
                "fs/read_text_file",
                {"sessionId": self.session_id, "path": path},
                30.0,
            )
            if isinstance(result, Mapping):
                return str(result.get("content") or "")
            return str(result or "")
        from app.tools.read import read

        return _tool_text(await read.ainvoke({"path": path}))

    async def write_text_file(self, path: str, content: str) -> None:
        """Write a file through the host callback, else the local write tool."""
        await self._authorize("write", {"path": path})
        if self._client_call is not None and self._host_supports("fs", "writeTextFile"):
            await self._client_call(
                "fs/write_text_file",
                {"sessionId": self.session_id, "path": path, "content": content},
                30.0,
            )
            return
        from app.tools.write import write

        await write.ainvoke({"path": path, "content": content})

    async def terminal_run(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout: float = 30.0,
    ) -> Any:
        """Run a shell command through the host terminal, else local bash."""
        await self._authorize("bash", {"command": command, "cwd": cwd})
        if self._client_call is not None and self._host_supports("terminal"):
            workdir = str(cwd or self.cwd)
            created = await self._client_call(
                "terminal/create",
                {
                    "sessionId": self.session_id,
                    "command": command,
                    "args": [],
                    "cwd": workdir,
                },
                timeout,
            )
            terminal_id = (
                created.get("terminalId") if isinstance(created, Mapping) else None
            )
            if terminal_id:
                await self._client_call(
                    "terminal/wait_for_exit",
                    {"sessionId": self.session_id, "terminalId": terminal_id},
                    timeout,
                )
                return await self._client_call(
                    "terminal/output",
                    {"sessionId": self.session_id, "terminalId": terminal_id},
                    timeout,
                )
        from app.tools.bash import bash

        args: dict[str, Any] = {"command": command, "timeout": timeout}
        if cwd is not None:
            args["cwd"] = cwd
        return _tool_text(await bash.ainvoke(args))

    async def configure_host_servers(self, servers: Any) -> None:
        """Open the host-provided MCP servers under ``acp__`` namespace."""
        specs: list[MCPServerSpec] = []
        for raw in servers or ():
            try:
                specs.append(_host_server_spec(raw))
            except Exception as exc:  # noqa: BLE001 - degrade this server only
                logger.warning("ACP host MCP server skipped: %s", exc)
        if not specs:
            return
        factory = MCPClientFactory(specs)
        self._mcp_factory = factory
        try:
            await factory.open_all()
            self._mcp_tools = await build_mcp_tools(
                factory, namespace="acp", install=False
            )
        except Exception as exc:  # noqa: BLE001 - session continues without them
            logger.warning("ACP host MCP tools degraded: %s", exc)

    async def _ensure_graph(self) -> Any:
        if self._graph is not None:
            return self._graph
        if self._checkpointer is None:
            self._checkpointer, _ = await resolve_checkpointer()
        if self._policy is None:
            self._policy = build_policy(None, agent_mode=self.agent_mode)
        self._graph = build_session_graph(
            self.session_id,
            self._checkpointer,
            policy=self._policy,
            extra_tools=self._mcp_tools,
            agent_mode=self.agent_mode,
        )
        return self._graph

    def _translate(self, kind: str, data: dict[str, Any]) -> list[dict[str, Any]]:
        """Map one normalized turn event to ACP ``session/update`` payloads."""
        if kind == "plan":
            entries = acp_plan_entries(data.get("entries") or [])
            return [{"sessionUpdate": "plan", "entries": entries}] if entries else []
        if kind == "token":
            text = str(data.get("content") or "")
            if not text:
                return []
            count_message_chunk()
            return [
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                }
            ]
        if kind == "tool_start":
            run_id = str(data.get("run_id") or "")
            tool = str(data.get("tool") or "tool")
            tool_id = run_id or f"{tool}-{len(self._tool_call_ids) + 1}"
            self._tool_call_ids[run_id] = tool_id
            return [
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": tool_id,
                    "title": tool,
                    "kind": tool_kind(tool),
                    "status": "in_progress",
                    "rawInput": data.get("args"),
                }
            ]
        if kind == "tool_end":
            run_id = str(data.get("run_id") or "")
            tool = str(data.get("tool") or "tool")
            output = str(data.get("output") or "")
            tool_id = self._tool_call_ids.get(run_id) or f"{tool}-1"
            return [
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": tool_id,
                    "status": "failed" if _looks_like_error(output) else "completed",
                    "rawOutput": output,
                }
            ]
        if kind == "tool_progress":
            tool = str(data.get("tool") or "tool")
            tool_id = self._tool_call_ids.get(tool) or tool
            is_final = data.get("label") == "final" or data.get("partial") is False
            return [
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": tool_id,
                    "status": "completed" if is_final else "in_progress",
                    "rawOutput": str(data.get("message") or ""),
                }
            ]
        return []

    async def _ask_permission(self, pending: PendingInterrupt | None) -> str:
        """Ask the host and map its answer onto the resume vocabulary."""
        if pending is None:
            decision = "deny"
            count_permission(decision)
            return decision
        tool = pending.tool
        args = dict(pending.args or {})
        self._permission_seq += 1
        tool_call_id = f"perm-{self._permission_seq}"
        decision = "deny"
        with timed_span(
            span_type="acp.permission",
            name="acp.permission",
            attributes={
                "acp.session_id": self.session_id,
                "acp.tool": tool,
            },
        ) as attributes:
            attributes["acp.tool"] = tool
            if self._client_call is not None:
                payload = {
                    "sessionId": self.session_id,
                    "toolCall": {
                        "toolCallId": tool_call_id,
                        "title": tool,
                        "kind": tool_kind(tool),
                        "status": "pending",
                        "rawInput": args,
                    },
                    "options": permission_options(),
                }
                try:
                    response = await self._client_call(
                        "session/request_permission", payload, PERMISSION_TIMEOUT_S
                    )
                except Exception as exc:  # noqa: BLE001 - fail closed
                    logger.warning("ACP permission request failed: %s", exc)
                    response = None
                option = select_permission_option(response)
                decision = _OPTION_DECISIONS.get(option, "deny")
            attributes["acp.decision"] = (
                "allow" if decision in {"approve", "always"} else "deny"
            )
        count_permission("allow" if decision in {"approve", "always"} else "deny")
        return decision

    async def prompt(self, text: str) -> AsyncIterator[dict[str, Any]]:
        """Run one prompt, yielding ACP ``session/update`` payloads.

        The final payload is ``{"sessionUpdate": "done", "stopReason": …}``
        which the server turns into the ``session/prompt`` result. The
        session's agent mode is bound for the whole turn (prompt builder,
        subagents, mode turn metrics); a mode switch arriving mid-turn
        applies to the next prompt.
        """
        mode = self.agent_mode
        with agent_mode_scope(mode):
            graph = await self._ensure_graph()
            config = default_run_config(self.session_id)
            with workspace_scope(self.cwd):
                with timed_span(
                    span_type="acp.prompt",
                    name="acp.prompt",
                    attributes={
                        "acp.session_id": self.session_id,
                        "acp.prompt_chars": len(text),
                    },
                ) as attributes:
                    yield {
                        "sessionUpdate": "plan",
                        "entries": self._current_plan_entries() or initial_plan(),
                    }
                    stream = stream_turn(graph, text, config)
                    rounds = 0
                    while True:
                        done: dict[str, Any] | None = None
                        async for kind, data in stream:
                            if kind == "done":
                                done = data
                                continue
                            for update in self._translate(kind, data):
                                yield update
                        if done is None:
                            attributes["acp.stop_reason"] = "refusal"
                            yield {"sessionUpdate": "done", "stopReason": "refusal"}
                            return
                        if done.get("status") != "interrupted":
                            status = str(done.get("status") or "ok")
                            yield {
                                "sessionUpdate": "plan",
                                "entries": self._current_plan_entries()
                                or final_plan(status),
                            }
                            stop = "end_turn" if status == "ok" else "refusal"
                            attributes["acp.stop_reason"] = stop
                            yield {"sessionUpdate": "done", "stopReason": stop}
                            return
                        if rounds >= MAX_PERMISSION_ROUNDS:
                            yield {
                                "sessionUpdate": "plan",
                                "entries": self._current_plan_entries()
                                or final_plan("failed"),
                            }
                            attributes["acp.stop_reason"] = "max_turn_requests"
                            yield {
                                "sessionUpdate": "done",
                                "stopReason": "max_turn_requests",
                            }
                            return
                        answer = await self._ask_permission(done.get("pending"))
                        rounds += 1
                        stream = stream_resume(graph, answer, config)

    async def close(self) -> None:
        """Close session-scoped MCP clients (idempotent)."""
        if self.closed:
            return
        self.closed = True
        if self._mcp_factory is not None:
            try:
                await self._mcp_factory.close_all()
            except Exception as exc:  # noqa: BLE001 - best effort
                logger.warning("ACP MCP close failed: %s", exc)


async def default_adapter_factory(
    session_id: str,
    cwd: str | Path | None,
    host_servers: Sequence[Any] | None = None,
    client_call: ClientCall | None = None,
) -> ACPSessionAdapter:
    """Build a real session adapter (validates ``cwd``)."""
    workspace = open_workspace(cwd) if cwd else Path.cwd()
    adapter = ACPSessionAdapter(session_id, workspace, client_call=client_call)
    if host_servers:
        await adapter.configure_host_servers(host_servers)
    return adapter
