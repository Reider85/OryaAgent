"""Shared session-agent runtime (M-20): one turn of the agent-loop for any client.

The FastAPI ``/sessions`` endpoints (M-20/M-24) own every consumer of
this runtime — the Chainlit UI reaches them over HTTP/SSE and no longer
assembles a graph itself (BACKLOG5 M-24). The pieces shared by the JSON
and SSE paths are: resolve a checkpointer, assemble the per-session
graph through the architectural seams, normalize LangGraph
``astream_events`` into UI-agnostic events, and detect the M-13
permission pause (PROMPT_MVP §9: «не дублировать logic между Chainlit
UI и FastAPI — общий app/core/ layer»).

* :func:`resolve_checkpointer` — Postgres first, in-memory fallback
  (``degraded=True`` when state will not survive a restart);
* :func:`build_session_graph` — ``build_graph`` wired with ``get_tools``
  / ``get_llm`` / ``get_policy`` / ``build_system_prompt`` /
  ``trim_messages`` (the UI and API never hardcode seams);
* :func:`stream_graph_events` / :func:`resume_graph_events` —
  ``astream_events(..., version="v2")`` normalized to
  ``token`` / ``tool_start`` / ``tool_end`` tuples;
* :func:`get_pending_interrupt` — extract the ``{"tool", "args",
  "reason"}`` payload a paused run carries (langgraph 1.2.x surfaces it
  on ``state.tasks[*].interrupts[*].value``);
* :func:`stream_turn` / :func:`stream_resume` — one full turn as an
  event stream (M-24): normalized events plus a terminal ``done``
  event holding the aggregated :class:`TurnResult` payload. The SSE
  endpoints forward the events as they arrive; :func:`run_turn` /
  :func:`run_resume` are thin wrappers that return only ``done``
  (JSON contract, M-20).

This module must stay free of Chainlit imports — it is imported by the
FastAPI layer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections.abc import AsyncIterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

from app.core.agent_modes import (
    DEFAULT_AGENT_MODE,
    agent_mode_scope,
    current_agent_mode,
    filter_tools_for_mode,
    normalize_agent_mode,
)
from app.core.config import get_settings
from app.core.context import trim_messages
from app.core.graph import (
    RECOVER_MESSAGE_MARKER,
    RECOVER_NODE_NAME,
    build_graph,
    resume_command,
)
from app.core.llm import get_llm
from app.core.memory.extractor import get_memory_extractor
from app.core.observability.pii import mask_text
from app.core.observability.sdk import AGENT_ID, AGENT_VERSION
from app.core.observability.span_metrics import record_agent_mode_turn
from app.core.observability.spans import (
    ORYA_SPAN_KEY,
    current_turn_trace_id,
    new_trace_id,
    set_turn_trace,
    timed_span,
)
from app.core.permissions import get_policy
from app.core.prefetch import get_prefetcher
from app.core.prompt import build_system_prompt
from app.core.security import check_injection, session_id_from_config
from app.core.tools import get_tools
from app.core.turn_report import build_turn_report, capture_snapshot
from app.db.checkpoints import get_checkpointer

logger = logging.getLogger(__name__)

#: Process-wide MemorySaver for degraded mode (singleton per process)
_memory_saver: Any = None
_memory_saver_degraded_logged = False

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

#: Normalized stream event emitted by :func:`stream_graph_events`.
StreamEvent = tuple[
    Literal[
        "token",
        "thinking",
        "tool_start",
        "tool_end",
        "tool_progress",
        "plan",
    ],
    dict[str, Any],
]

#: One full turn as a stream (M-24): the normalized events followed by a
#: terminal ``done`` event carrying the aggregated :class:`TurnResult`
#: payload (``status`` / ``reply`` / ``tool_steps`` / ``pending``).
TurnStreamEvent = tuple[
    Literal[
        "token",
        "thinking",
        "tool_start",
        "tool_end",
        "tool_progress",
        "plan",
        "done",
    ],
    dict[str, Any],
]

#: Cap for tool input/output text rendered inside a step card.
STEP_PREVIEW_CHARS = 4000


def _thinking_text(chunk: Any) -> str:
    """Extract reasoning/thinking tokens from an LLM stream chunk.

    Providers expose chain-of-thought differently: DeepSeek/GLM OpenAI-compatible
    endpoints put it in ``additional_kwargs["reasoning_content"]`` (or
    ``reasoning``), while Anthropic streaming sends typed content blocks
    (``{"type": "thinking", "thinking": "..."}``). Returns ``""`` for ordinary
    answer chunks so the UI can render a separate collapsible Thinking block.
    """
    parts: list[str] = []
    kwargs = getattr(chunk, "additional_kwargs", None)
    if isinstance(kwargs, dict):
        for key in ("reasoning_content", "reasoning", "thinking"):
            value = kwargs.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
    content = getattr(chunk, "content", None)
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") in {
                "thinking",
                "redacted_thinking",
            }:
                text = block.get("thinking") or block.get("text") or ""
                if isinstance(text, str) and text:
                    parts.append(text)
    return "".join(parts)


def _from_cache(output: Any) -> bool:
    """True when a tool result came from the M-21 cache.

    ``ToolMessage.metadata`` carries ``{"from_cache": True}`` on a hit
    (``from_cache_result()``); non-ToolMessage outputs (plain strings,
    test doubles) are misses.
    """
    metadata = getattr(output, "metadata", None)
    if not isinstance(metadata, dict):
        return False
    return bool(metadata.get("from_cache"))


def content_text(content: Any) -> str:
    """Flatten message/tool content (str or content blocks) into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def preview(value: Any, limit: int = STEP_PREVIEW_CHARS) -> str:
    """Render tool input/output as bounded text for a step card."""
    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    else:
        text = content_text(value)
    if len(text) > limit:
        return f"{text[:limit]}... (+{len(text) - limit} chars)"
    return text


async def _stream_normalized(
    graph: Any, payload: Any, config: dict[str, Any]
) -> AsyncIterator[StreamEvent]:
    """Run ``graph.astream_events`` and normalize into UI events.

    Chat-model token chunks become ``token`` events, tool calls become
    ``tool_start`` / ``tool_end`` pairs keyed by LangGraph ``run_id``.
    Since M-28 a failed tool emits ``on_tool_error`` (langgraph never
    produces ``on_tool_end`` for it) — that is normalized to a ``tool_end``
    too, so the step card closes with the error text instead of hanging.
    Since P-05 long tools emit LangChain ``on_custom_event`` events which are
    normalized to ``tool_progress`` frames; P-34 emits ``plan`` custom events
    for todo/subagent status updates. Reasoning-model thinking chunks are
    emitted as ``thinking`` frames (kept separate from answer ``token``
    frames); ``tool_end`` carries the outcome status and duration. Internal
    chain events are ignored. An interrupted run simply ends
    the iteration; the caller probes the checkpoint state afterwards
    (``state.next != ()``).

    Tokens produced inside the M-28 ``recover`` node are dropped: that
    call is the model talking to itself about alternatives — its prose
    must not end up in the final assistant reply (the terminal ``done``
    falls back to :func:`final_answer_text` when the recovery answer is
    the last word of the turn).
    """
    tool_starts: dict[str, float] = {}

    def _duration_ms(run_id: str) -> int | None:
        started = tool_starts.pop(run_id, None)
        if started is None:
            return None
        return max(0, int((time.monotonic() - started) * 1000))

    async for event in get_prefetcher().stream_with_prefetch(graph, payload, config):
        kind = event.get("event")
        data = event.get("data") or {}
        run_id = str(event.get("run_id") or "")
        if kind == "on_chat_model_stream":
            node = str((event.get("metadata") or {}).get("langgraph_node") or "")
            if node == RECOVER_NODE_NAME:
                continue
            chunk = data.get("chunk")
            thinking = _thinking_text(chunk)
            if thinking:
                yield "thinking", {"content": thinking}
            text = content_text(getattr(chunk, "content", None))
            if text:
                yield "token", {"content": text}
        elif kind == "on_tool_start":
            tool_starts[run_id] = time.monotonic()
            yield (
                "tool_start",
                {
                    "run_id": run_id,
                    "tool": event.get("name"),
                    "args": data.get("input"),
                },
            )
        elif kind == "on_tool_end":
            output = data.get("output")
            yield (
                "tool_end",
                {
                    "run_id": run_id,
                    "tool": event.get("name"),
                    "output": content_text(getattr(output, "content", output)),
                    "from_cache": _from_cache(output),
                    "status": "ok",
                    "duration_ms": _duration_ms(run_id),
                    "error": "",
                },
            )
        elif kind == "on_tool_error":
            # M-28: langgraph emits on_tool_error (never on_tool_end) for a
            # failed call — close the step card with the error as output.
            error = content_text(data.get("error")) or "tool failed"
            yield (
                "tool_end",
                {
                    "run_id": run_id,
                    "tool": event.get("name"),
                    "output": error,
                    "from_cache": False,
                    "status": "error",
                    "duration_ms": _duration_ms(run_id),
                    "error": error,
                },
            )
        elif kind == "on_custom_event" and event.get("name") == "tool_progress":
            if isinstance(data, dict) and data.get("kind") == "tool_progress":
                yield (
                    "tool_progress",
                    {
                        "run_id": str(event.get("run_id") or run_id or ""),
                        "tool": data.get("tool"),
                        "message": str(data.get("message") or ""),
                        "progress": data.get("progress", 0.0),
                        "partial": bool(data.get("partial", True)),
                    },
                )
        elif kind == "on_custom_event" and event.get("name") == "plan":
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                yield (
                    "plan",
                    {
                        "entries": data["entries"],
                        "source": str(data.get("source") or "todo_write"),
                    },
                )


def _stamp_turn(message: Any) -> Any:
    """Stamp a message with the current turn trace id (A-06).

    User/tool events carry only the turn root (``trace_id``); the LLM
    seam adds the full ``{"trace_id", "span_id"}`` on assistant
    messages. The ids land in the JSONL projection via
    ``additional_kwargs`` — the cross-link to Langfuse traces.
    """
    trace_id = current_turn_trace_id()
    if trace_id is None:
        return message
    kwargs = getattr(message, "additional_kwargs", None)
    if isinstance(kwargs, dict):
        kwargs[ORYA_SPAN_KEY] = {"trace_id": trace_id}
    return message


def _agent_loop_span(task_input: str, extra: dict[str, Any] | None = None) -> Any:
    """A-16 ``agent.loop`` root span for one turn, or a no-op context.

    A-17: merges pending span attributes (cost.over_budget etc.) from
    cost_router. Gated by ``settings.agent_obs_enabled`` (kill-switch:
    the context yields a plain dict and emits nothing). ``task.input``
    is PII-masked through the agent_obs detector (fail-closed, A-16).
    P-41: stamps ``agent.mode`` and counts the turn per mode regardless of
    the span kill-switch.
    """
    mode = current_agent_mode()
    record_agent_mode_turn(mode)
    try:
        if not get_settings().agent_obs_enabled:
            return nullcontext({})
    except Exception:  # pragma: no cover - settings fault -> no span
        return nullcontext({})
    attributes: dict[str, Any] = {
        "agent.id": AGENT_ID,
        "agent.version": AGENT_VERSION,
        "agent.mode": mode,
        "task.input": mask_text(task_input),
    }
    if extra:
        attributes.update(extra)
    # A-17: consume pending attributes (e.g. cost.over_budget from cost_router)
    from app.core.observability.spans import take_pending_span_attributes

    pending = take_pending_span_attributes()
    if pending:
        attributes.update(pending)
    return timed_span(
        span_type="agent.loop",
        name=f"agent.loop:{AGENT_ID}",
        attributes=attributes,
    )


async def stream_graph_events(
    graph: Any, user_input: str, config: dict[str, Any]
) -> AsyncIterator[StreamEvent]:
    """Run one user turn through the graph, yielding normalized UI events.

    The user text is scanned for prompt-injection patterns first (M-22):
    a suspected hit is audited into ``memory_audit_log`` and counted, but
    the message itself is never blocked or rewritten (BACKLOG5 M-22:
    «запретить нельзя — только warn»).

    Every turn binds one trace id (A-06) so the spans it produces and
    the JSONL events it projects share a single Langfuse trace. The
    contextvar is bound inside the stream (not around it) — the reset
    writes ``None`` because a stream may be driven from more than one
    task context. A-16 wraps the turn in an ``agent.loop`` span that
    joins the same trace (emitted before the reset, so the turn id is
    still bound).
    """
    check_injection(
        user_input,
        source="user_input",
        session_id=session_id_from_config(config),
    )
    try:
        snapshot = capture_snapshot()
    except Exception:  # noqa: BLE001 - reporting must never block a turn
        logger.debug("workspace snapshot unavailable", exc_info=True)
        snapshot = None
    set_turn_trace(new_trace_id())
    try:
        with _agent_loop_span(user_input):
            payload: dict[str, Any] = {
                "messages": [_stamp_turn(HumanMessage(user_input))]
            }
            if snapshot is not None:
                payload["turn_snapshot"] = snapshot
            async for event in _stream_normalized(graph, payload, config):
                yield event
    finally:
        set_turn_trace(None)


async def resume_graph_events(
    graph: Any, answer: str, config: dict[str, Any]
) -> AsyncIterator[StreamEvent]:
    """Resume an interrupted run (M-16), yielding normalized UI events.

    The payload is ``resume_command(answer)`` — the same contract the
    ``human`` node (M-13) interprets (``approve`` / ``deny`` /
    ``always``). A resume is a turn of its own (A-06): it binds a fresh
    trace id for the spans it emits. A-16 records it as an
    ``agent.loop`` span with ``task.resume=true``.
    """
    set_turn_trace(new_trace_id())
    try:
        with _agent_loop_span(answer, {"task.resume": "true"}):
            async for event in _stream_normalized(
                graph, resume_command(answer), config
            ):
                yield event
    finally:
        set_turn_trace(None)


async def resolve_checkpointer() -> tuple[Any, bool]:
    """Return ``(checkpointer, degraded)`` for a session.

    PostgreSQL first (M-03/M-14 persistence); on any failure — no
    database, incompatible event loop — fall back to the in-memory
    ``MemorySaver`` so clients still run. ``degraded=True`` means state
    will not survive a restart.
    """
    global _memory_saver, _memory_saver_degraded_logged
    try:
        return await get_checkpointer(), False
    except Exception as exc:
        if not _memory_saver_degraded_logged:
            logger.warning(
                "Postgres checkpointer unavailable (%s); using in-memory MemorySaver "
                "(state will not survive restarts)",
                exc,
            )
            _memory_saver_degraded_logged = True
        if _memory_saver is None:
            _memory_saver = MemorySaver()
        return _memory_saver, True


def reset_memory_saver() -> None:
    """Reset the degraded-mode MemorySaver singleton (for testing and restarts)."""
    global _memory_saver, _memory_saver_degraded_logged
    _memory_saver = None
    _memory_saver_degraded_logged = False


async def has_pending_interrupt(graph: Any, config: dict[str, Any]) -> bool:
    """True when the run paused at the permission gate (M-13 ``human``)."""
    try:
        state = await graph.aget_state(config)
    except Exception:
        return False
    return bool(getattr(state, "next", None))


async def final_answer_text(graph: Any, config: dict[str, Any]) -> str:
    """Latest assistant text from checkpoint state (non-streaming fallback).

    Skips tool-call messages: their content is empty and would shadow
    the real answer. Only used when the run did not pause and the model
    emitted no token chunks.
    """
    try:
        state = await graph.aget_state(config)
    except Exception:
        return ""
    messages = (state.values or {}).get("messages") or []
    for msg in reversed(messages):
        if not isinstance(msg, AIMessage) or msg.tool_calls:
            continue
        kwargs = getattr(msg, "additional_kwargs", None)
        if isinstance(kwargs, dict) and kwargs.get(RECOVER_MESSAGE_MARKER):
            # Recover-node prose is model self-talk, never the final answer.
            continue
        return content_text(msg.content)
    return ""


def _agent_mode_prompt_fn(base: Any, agent_mode: str) -> Any:
    """Run the injected system-prompt seam inside the turn's agent-mode scope.

    ``build_system_prompt`` reads ``current_agent_mode()`` at graph execution
    time, not when the graph is assembled. Wrapping the callable (instead of
    binding the ContextVar around ``build_session_graph``) guarantees the
    prompt sees the mode even when the turn runs later in another task.
    """

    def build(state: Any, tools: Any) -> Any:
        with agent_mode_scope(agent_mode):
            return base(state, tools)

    return build


def build_session_graph(
    thread_id: str,
    checkpointer: Any,
    *,
    model: Any = None,
    provider: str | None = None,
    policy: Any | None = None,
    system_prompt_fn: Any | None = None,
    extra_tools: Any = (),
    tool_choice: str | None = None,
    until: Any | None = None,
    agent_mode: str = DEFAULT_AGENT_MODE,
) -> CompiledStateGraph:
    """Assemble the per-session graph through the architectural seams.

    Tools (M-12), model (M-01), policy (M-13), system prompt (M-05) and
    context trimming (M-06) are all injected — callers never hardcode a
    tool list or a prompt.

    ``model`` is a model alias from ``models.yaml`` (resolved through
    the ``get_llm`` seam) or an already-built chat-model instance;
    ``provider`` optionally pins the providers.yaml provider (None =
    «Auto» — the alias' own provider or the config/env default);
    ``policy`` is a :class:`~app.core.permissions.PermissionPolicy`.
    ``extra_tools`` appends session-scoped tools (e.g. the P-30 ACP
    host MCP bridge) after the built-in registry. ``tool_choice`` (P-38)
    restricts only the first agent call of a planner turn.
    ``agent_mode`` (P-40) filters the combined tool list (built-in + MCP +
    ``extra_tools``) through the read-only allowlist and scopes the prompt
    fn; the permission gate is enforced by the mode-aware ``policy``.
    """
    if model is None:
        llm = get_llm(provider=provider)
    elif isinstance(model, str):
        llm = get_llm(provider=provider, model=model)
    else:
        llm = model
    tools = filter_tools_for_mode(
        list(get_tools(thread_id)) + list(extra_tools or ()), agent_mode
    )
    resolved_mode = normalize_agent_mode(agent_mode)
    prompt_fn = system_prompt_fn or build_system_prompt
    # In build mode with an untainted contextvar, pass the seam through
    # unwrapped (identity matters to existing wiring tests); read-only modes
    # and nested overrides need an explicit scope at prompt-build time.
    if resolved_mode != DEFAULT_AGENT_MODE or current_agent_mode() != resolved_mode:
        prompt_fn = _agent_mode_prompt_fn(prompt_fn, agent_mode)
    with agent_mode_scope(agent_mode):
        return build_graph(
            tools,
            llm,
            checkpointer,
            policy if policy else get_policy(agent_mode=agent_mode),
            system_prompt_fn=prompt_fn,
            trim_fn=trim_messages,
            session_id=thread_id,
            tool_choice=tool_choice,
            until=until,
        )


@dataclass(frozen=True)
class PendingInterrupt:
    """One permission pause extracted from a checkpoint state snapshot."""

    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


def get_pending_interrupt(state: Any) -> PendingInterrupt | None:
    """Extract the permission payload from ``graph.aget_state`` output.

    The human node (M-13) pauses via
    ``interrupt({"tool", "args", "reason"})``; the paused task carries
    that payload on ``state.tasks[*].interrupts[*].value``. Returns
    ``None`` when no task holds a permission interrupt (finished run, a
    pause raised elsewhere, or an unreadable state object).
    """
    for task in getattr(state, "tasks", None) or ():
        for pending in getattr(task, "interrupts", None) or ():
            value = getattr(pending, "value", None)
            if isinstance(value, dict) and "tool" in value:
                return PendingInterrupt(
                    tool=str(value.get("tool", "")),
                    args=dict(value.get("args") or {}),
                    reason=str(value.get("reason") or ""),
                )
    return None


@dataclass
class TurnResult:
    """Aggregated outcome of one non-interactive (API) turn or resume."""

    status: Literal["ok", "interrupted"]
    reply: str = ""
    tool_steps: list[dict[str, Any]] = field(default_factory=list)
    pending: PendingInterrupt | None = None
    #: BETA-LIMITS: soft-stop reason (``doom_loop`` / ``recursion_guard`` /
    #: ``condition``); empty when the model stopped naturally.
    stop_reason: str = ""
    #: Deterministic completion report (changed files, checks, summary);
    #: ``None`` when no workspace snapshot/tool evidence was available.
    report: dict[str, Any] | None = None


async def _aggregate_turn(
    events: AsyncIterator[StreamEvent],
    graph: Any,
    config: dict[str, Any],
) -> AsyncIterator[TurnStreamEvent]:
    """Forward one turn's events and finish with a terminal ``done``.

    Accumulates token text into ``reply`` and tool calls into
    ``tool_steps`` (``{run_id, tool, args, output, from_cache}``) on the
    way, so the JSON (M-20) and SSE (M-24) paths share a single
    aggregation; P-05 ``tool_progress`` frames are forwarded but never
    counted as tool calls. The checkpoint state then decides the status: a
    pending
    permission interrupt yields ``interrupted`` plus the extracted
    payload (answered via ``/sessions/{id}/resume``); otherwise ``ok``,
    falling back to the latest checkpointed assistant text when the
    model emitted no token chunks.
    """
    reply_parts: list[str] = []
    tool_steps: list[dict[str, Any]] = []
    steps_by_run: dict[str, dict[str, Any]] = {}

    async for kind, data in events:
        if kind == "token":
            reply_parts.append(data["content"])
        elif kind == "tool_start":
            step = {
                "run_id": data["run_id"],
                "tool": data.get("tool"),
                "args": data.get("args"),
                "output": "",
                "from_cache": False,
                "status": "ok",
                "duration_ms": None,
            }
            tool_steps.append(step)
            steps_by_run[data["run_id"]] = step
        elif kind in {"thinking", "tool_progress", "plan"}:
            pass
        else:  # tool_end
            step = steps_by_run.get(str(data.get("run_id")))
            if step is None:
                step = {
                    "run_id": data.get("run_id"),
                    "tool": data.get("tool"),
                    "args": None,
                    "output": "",
                    "from_cache": False,
                    "status": "ok",
                    "duration_ms": None,
                }
                tool_steps.append(step)
            step["output"] = data.get("output") or ""
            step["from_cache"] = bool(data.get("from_cache"))
            step["status"] = str(data.get("status") or "ok")
            step["duration_ms"] = data.get("duration_ms")
        yield kind, data

    try:
        state = await graph.aget_state(config)
    except Exception:
        state = None
    values = getattr(state, "values", None) or {}
    stop_reason = (
        str(values.get("stop_reason") or "") if isinstance(values, dict) else ""
    )

    if state is not None and getattr(state, "next", None):
        yield (
            "done",
            {
                "status": "interrupted",
                "reply": "".join(reply_parts),
                "tool_steps": tool_steps,
                "pending": get_pending_interrupt(state),
                "stop_reason": stop_reason,
                "report": None,
            },
        )
        return

    reply = "".join(reply_parts)
    if not reply:
        reply = await final_answer_text(graph, config)

    # Deterministic completion report: only when the turn was started through
    # stream_graph_events (which captures the pre-turn workspace snapshot).
    report: dict[str, Any] | None = None
    snapshot = values.get("turn_snapshot") if isinstance(values, dict) else None
    if isinstance(snapshot, dict):
        try:
            report = build_turn_report(
                snapshot=snapshot,
                messages=list(values.get("messages") or []),
                reply=reply,
                status="ok",
                stop_reason=stop_reason,
                todos=list(values.get("todo") or []),
                tool_steps=tool_steps,
            )
            markdown = str(report.get("markdown") or "")
            if markdown:
                reply = f"{reply}\n\n{markdown}" if reply else markdown
        except Exception:  # noqa: BLE001 - report must never fail the turn
            logger.debug("completion report failed", exc_info=True)
            report = None

    # Trigger memory extraction after turn completion (B-22)
    try:
        session_id = config.get("configurable", {}).get("thread_id")
        if session_id:
            extractor = await get_memory_extractor()
            should_extract = await extractor.should_extract(session_id)
            if should_extract:
                # Run extraction in background to not block the turn
                asyncio.create_task(extractor.extract_facts(session_id))
                logger.debug(f"Triggered memory extraction for session {session_id}")
    except Exception as e:
        logger.error(f"Failed to trigger memory extraction: {e}")

    yield (
        "done",
        {
            "status": "ok",
            "reply": reply,
            "tool_steps": tool_steps,
            "pending": None,
            "stop_reason": stop_reason,
            "report": report,
        },
    )


async def stream_turn(
    graph: Any, user_input: str, config: dict[str, Any]
) -> AsyncIterator[TurnStreamEvent]:
    """One user turn as an event stream (M-24): tokens, tool steps, ``done``.

    The SSE endpoint forwards every event as it arrives; the terminal
    ``done`` event carries the aggregated outcome (``status``, ``reply``,
    ``tool_steps``, ``pending``).
    """
    stream = stream_graph_events(graph, user_input, config)
    async for event in _aggregate_turn(stream, graph, config):
        yield event


async def stream_resume(
    graph: Any, answer: str, config: dict[str, Any]
) -> AsyncIterator[TurnStreamEvent]:
    """Resume an interrupted run as an event stream (M-24 ``/resume``).

    Same contract as :func:`stream_turn`, starting from
    ``resume_command(answer)``; a batch may pause again, so the caller
    must handle another ``interrupted`` ``done``.
    """
    stream = resume_graph_events(graph, answer, config)
    async for event in _aggregate_turn(stream, graph, config):
        yield event


async def _final_done(events: AsyncIterator[TurnStreamEvent]) -> TurnResult:
    """Consume a turn stream and return only its ``done`` payload."""
    async for kind, data in events:
        if kind == "done":
            report = data.get("report")
            return TurnResult(
                status=data["status"],
                reply=data["reply"],
                tool_steps=data["tool_steps"],
                pending=data["pending"],
                stop_reason=str(data.get("stop_reason") or ""),
                report=report if isinstance(report, dict) else None,
            )
    raise RuntimeError("turn stream ended without a 'done' event")


async def run_turn(graph: Any, user_input: str, config: dict[str, Any]) -> TurnResult:
    """Drive one user turn to completion (or permission pause) for API clients.

    Thin wrapper over :func:`stream_turn`: same aggregation, no event
    forwarding ? the JSON contract of ``POST /sessions/{id}/messages``
    (M-20). ``status="interrupted"`` carries the pending tool call the
    client answers via ``POST /sessions/{id}/resume``.
    """
    return await _final_done(stream_turn(graph, user_input, config))


async def run_resume(graph: Any, answer: str, config: dict[str, Any]) -> TurnResult:
    """Resume an interrupted run for API clients (M-20 ``/resume``).

    Same aggregation as :func:`run_turn` but starting from
    ``resume_command(answer)``; a batch may pause again (one tool call
    per interrupt), so the result may be ``interrupted`` once more.
    """
    return await _final_done(stream_resume(graph, answer, config))
