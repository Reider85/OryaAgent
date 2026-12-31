"""Chainlit UI (M-15/M-16/M-17, M-24): chat over the FastAPI SSE endpoints.

Chainlit is a pure HTTP client of the FastAPI server (BACKLOG5 M-24,
ARCHITECT5 §6.7) — it never assembles or drives a graph itself:

    Chainlit UI  →  FastAPI /sessions/{id}/messages (?stream=true)  →  LangGraph

``on_chat_start`` creates the session through ``POST /sessions`` and
keeps the ``thread_id`` in ``cl.user_session``; ``on_message`` posts the
turn and renders the SSE frames (``token`` / ``tool_start`` /
``tool_progress`` (P-05) / ``tool_end`` / ``plan`` (P-34) / ``interrupt`` /
``budget`` / ``done``) into ``cl.Message`` tokens and ``cl.Step`` tool cards.
Moving the graph into the server
removes the streaming duplication between Chainlit and the future
Next.js client — the reason M-24 exists.

M-16 closes the permission gate (M-13): an ``interrupt`` frame (or an
``interrupted`` ``done``) carries the pending tool call, the handler
shows the Approve / Deny / don't-ask-again buttons
(:mod:`app.ui.interrupt`) and resumes through
``POST /sessions/{id}/resume?stream=true``, streaming the continuation
into the same reply. A batch may pause several times, so the handler
loops until the run reports a non-interrupted status.

M-17 keeps the session sidebar and the settings panel: the sidebar lists
sessions via ``GET /sessions`` and restores history from
``GET /sessions/{id}``; the panel persists model / permission mode /
allow-list to the settings file, and every request carries that state to
the server, which builds the model and the policy for the session. The
Model combobox depends on the Provider one — Chainlit has no dependent
selects, so the panel re-sends itself (``on_settings_edit`` while the
dialog is open, ``on_settings_update`` on Confirm) with the model list
re-filtered to the selected provider.

Both chat-level panels of M-17 — the sidebar and the «Open project»
folder picker — are single messages updated in place: a repeated click
rewrites the stored message instead of stacking another window whose
stale buttons drive some other message.

M-26 adds the ``/learn`` slash-command (BACKLOG6): a message starting
with ``/learn [name] [description]`` is *not* a chat turn — it calls
``POST /sessions/{id}/learn`` (capture the last successful tool-call
sequence into ``LEARNED.md``) and renders the
``✅ Learned: learn_001 → LEARNED.md (compacted: false)`` feedback.
Chainlit 2.x has no ``on_slash_command`` hook, so the command is parsed
at the top of ``on_message``.

M-27 adds the ``/memory*`` family the same way: ``/memory`` (cat the four
L0 files), ``/memory stats`` / ``/memory/stats`` and ``/memory compact`` /
``/memory/compact`` call the session-scoped endpoints and render a stats
table, a per-file compaction report or the markdown content — again never
a chat turn.

P-38 adds eight preset commands (``/review``, ``/explain``, ``/audit``,
``/plan``, ``/compare``, ``/check``, ``/history``, ``/component``). Unlike
the local commands above they are ordinary chat turns: the command text
travels in the ``command`` field of the turn/resume request and the server
builds the system-prompt preset through ``app.core.slash``.

P-42 adds the Build / Plan / Architect switch to the settings panel: the
mode is session-scoped on the server (``sessions.agent_mode``), read through
``GET /sessions/{id}`` and switched with ``PATCH /sessions/{id}``. The UI
never stores it in ``settings.json`` and never sends it in a turn payload —
the sidebar reports the active mode while the next turn picks it up from the
session row. ``/plan`` (P-38) remains a one-shot preset.

The «Open project» picker is a Chainlit ``CustomElement``
(``public/elements/FolderPicker.jsx``) that behaves like a regular folder
browser: clicking a folder row navigates into it, and the **Open this
folder** button selects the folder currently shown. Once a project is
opened the card folds into a one-line confirmation with a **Change
project** action, so the picker never keeps a whole window open after the
choice. The Python ``picker_*`` action callbacks bridge those clicks to
the FastAPI session PATCH.

Failure modes: an unreachable API server (``ORYA_API_URL``) leaves the
chat with an explanatory message instead of a session; a database outage
degrades to a locally generated ``thread_id`` and ``degraded: true`` in
the ``done`` frame (the server logs best-effort in stream mode).
"""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import chainlit as cl
import httpx
from chainlit.config import config as cl_config
from chainlit.input_widget import Select, Switch, TextInput

from app.core.agent import PendingInterrupt, content_text, preview
from app.core.agent_modes import DEFAULT_AGENT_MODE, modes_info, normalize_agent_mode
from app.core.config import get_settings
from app.core.logging_setup import install_file_logger
from app.core.slash import get_slash_registry
from app.ui.interrupt import TIMEOUT, ask_permission, format_prompt
from app.ui.settings import (
    UISettings,
    load_settings,
    model_choices,
    provider_choices,
    save_settings,
)
from app.ui.skills import get_skills_ui

# Chainlit auto-activates its own ChainlitDataLayer whenever DATABASE_URL is
# in the environment (the start scripts export it for migrations + API) and
# then writes to its `Thread` table — which this schema never creates, so
# every disconnect logged `relation "Thread" does not exist`. Session
# persistence is the API's job since M-24 (the UI is a pure httpx client), so
# a truthy no-op factory disables the auto-detection branch (chainlit's
# `get_data_layer` checks `config.code.data_layer` *before* DATABASE_URL and
# a callable returning None leaves the app with no data layer at all).
cl_config.code.data_layer = lambda: None

# ``.chainlit/`` is gitignored, so wire the custom stylesheet in code as well
# (the deploy image copies ``public/`` but not ``.chainlit/``).
cl_config.ui.custom_css = "/public/stylesheet.css"

logger = logging.getLogger(__name__)

# logs/ui.log — the start scripts' stdout/stderr redirect loses the handles
# of the uv launcher on Windows, so the app writes its own file log.
install_file_logger(
    "ui.log",
    level=getattr(
        logging, str(get_settings().log_level or "INFO").upper(), logging.INFO
    ),
)

#: No connect/write deadline on reads — a turn may stream for minutes.
_API_TIMEOUT = httpx.Timeout(10.0, read=None)

#: Ask-prompt fallback when a pause carries no readable payload.
_INTERRUPT_HINT = (
    "Run paused at the permission gate, but the pending tool call could "
    "not be read — send the message again. Set "
    "`ORYA_PERMISSION_POLICY=permissive` or add allow rules in "
    "`~/.orya/permissions.yml` to let tools run without prompting."
)

#: Shown when the chat has no session yet (the API refused to start).
_SESSION_HINT = (
    "No active session — reload the page. If the FastAPI server is not "
    "running, start it with `make dev`."
)

#: ``ask_permission`` answer → ``decision`` of ``POST /sessions/{id}/resume``.
_DECISIONS = {"approve": "allow", "deny": "deny", "always": "always"}

#: Shown when a permission prompt timed out: the run stays paused server-side
#: (it is never auto-denied); the next message re-opens the prompt.
_PERMISSION_PAUSED_HINT = (
    "Run is **paused** waiting for permission to run `{tool}`. "
    "Nothing was denied and nothing was executed. Send any message to "
    "show the Approve / Deny / Always prompt again, or configure an "
    "allow rule in `~/.orya/permissions.yml` / `ORYA_PERMISSION_POLICY=permissive`."
)


def _pending_to_dict(pending: PendingInterrupt) -> dict[str, Any]:
    """Serialize a pending interrupt for ``cl.user_session``."""
    return {"tool": pending.tool, "args": pending.args, "reason": pending.reason}


def _store_pending(pending: PendingInterrupt | None) -> None:
    """Remember (or clear) the permission pause for this UI session."""
    cl.user_session.set(
        "pending_interrupt", _pending_to_dict(pending) if pending is not None else None
    )


async def _send_degraded_warning() -> None:
    """Tell the user that persistence is unavailable for this session."""
    await cl.Message(
        content=(
            "Chat session is running in degraded mode (memory not persisted "
            "between restarts). Some features may not work as expected."
        )
    ).send()


class ApiError(Exception):
    """The FastAPI server answered with an error status."""


# --- API transport ---------------------------------------------------------


def api_url() -> str:
    """Base URL of the FastAPI server (``ORYA_API_URL`` setting)."""
    return get_settings().api_url.rstrip("/")


def make_client() -> httpx.AsyncClient:
    """HTTP client bound to the API server (one per handler call)."""
    return httpx.AsyncClient(base_url=api_url(), timeout=_API_TIMEOUT)


def settings_payload(settings: UISettings) -> dict[str, Any]:
    """Settings-panel state sent with every turn/resume (M-24 overrides).

    ``working_dir`` is deliberately excluded: the server-side session row is
    the source of truth for the open project, and shipping the global UI
    default here would let a stale default overwrite (and re-persist over)
    a project opened for this session. Project changes go through
    ``PATCH /sessions/{id}`` (folder browser / settings Confirm instead).
    """
    return {
        "model": settings.model,
        "provider": settings.provider,
        "permission_mode": settings.permission_mode,
        "allow_list": list(settings.allow_list),
        "auto_approve": settings.auto_approve,
    }


def slash_payload(text: str) -> dict[str, Any]:
    """Send a recognized P-38 command to the server; never build a preset."""
    if get_slash_registry().resolve(text) is None:
        return {}
    return {"command": text}


async def iter_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, Any]]:
    """Parse a Server-Sent-Events line stream into ``(event, data)`` pairs.

    Implements the SSE framing rules the API emits: events are separated
    by a blank line, fields are ``event:`` / ``data:`` (a single space
    after the colon is optional), ``data`` lines join with ``\\n``,
    comment lines start with ``:`` and a missing event name means
    ``message``. Data is JSON-decoded; a non-JSON payload is passed
    through as text.
    """
    event = "message"
    data_lines: list[str] = []
    async for line in lines:
        line = line.rstrip("\r")
        if line == "":
            if data_lines:
                yield event, _decode_sse("\n".join(data_lines))
            event, data_lines = "message", []
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if not sep:
            continue
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value
        elif field == "data":
            data_lines.append(value)
    if data_lines:
        yield event, _decode_sse("\n".join(data_lines))


def _decode_sse(payload: str) -> Any:
    """JSON-decode an SSE data field; non-JSON payloads pass through."""
    try:
        return json.loads(payload)
    except ValueError:
        return payload


# --- rendering --------------------------------------------------------------


def _tool_summary(tool: str, args: Any) -> str:
    """Short one-line description of a tool call (shown in its card header)."""
    if not isinstance(args, dict):
        return ""
    if tool == "bash":
        return str(args.get("command") or args.get("cmd") or "")
    if tool in {"write", "edit", "read", "delete", "mkdir", "move", "copy", "chmod"}:
        return str(args.get("path") or "")
    if tool in {"grep", "rg"}:
        return " ".join(
            str(part) for part in (args.get("pattern"), args.get("path")) if part
        )
    if tool in {"glob", "find", "list"}:
        return str(args.get("pattern") or args.get("path") or "")
    try:
        text = json.dumps(args, ensure_ascii=False, default=str)
        return text[:120] + ("…" if len(text) > 120 else "")
    except (TypeError, ValueError):
        return str(args)[:120]


class ToolCard:
    """Claude/OpenCode-style tool card backed by a ``ToolCallCard`` JSX element.

    One message per tool call; the element's ``props`` are patched in place on
    ``tool_progress`` and ``tool_end`` so the thread never stacks duplicates.
    """

    def __init__(self, data: dict[str, Any]) -> None:
        self.tool = str(data.get("tool") or "tool")
        self.name = self.tool
        self.output = ""
        self.props: dict[str, Any] = {
            "tool": self.tool,
            "args": data.get("args"),
            "summary": _tool_summary(self.tool, data.get("args")),
            "output": "",
            "status": "running",
            "durationMs": None,
            "fromCache": False,
            "error": "",
            "progress": None,
            "progressMessage": "",
            "progressLabel": "",
        }
        self.element = cl.CustomElement(name="ToolCallCard", props=dict(self.props))
        self.element.content = json.dumps(self.props)
        self.message = cl.Message(content="", elements=[self.element])

    async def send(self) -> None:
        await self.message.send()

    async def update(self, **changes: Any) -> None:
        changed = {
            key: val for key, val in changes.items() if self.props.get(key) != val
        }
        if not changed:
            return
        self.props.update(changed)
        self.element.props = dict(self.props)
        self.element.content = json.dumps(self.props)
        await self.element.update()

    async def close(self, status: str = "ok") -> None:
        """Mark an unfinished tool as ended when the run stops, pauses or fails."""
        if self.props.get("status") == "running":
            self.output = self.output or (
                "(waiting for approval)"
                if status == "paused"
                else "(no output — run ended)"
            )
            await self.update(status=status, output=self.output)


class TurnStatus:
    """Persistent status/progress bar for one turn (``TurnStatus`` JSX element)."""

    def __init__(self, *, mode: str | None = None) -> None:
        self.props: dict[str, Any] = {
            "status": "running",
            "tool": None,
            "toolsDone": 0,
            "planDone": 0,
            "planTotal": 0,
            "startedAt": int(time.time() * 1000),
            "elapsed": 0,
            "stopReason": "",
            "error": "",
            "mode": mode,
        }
        self.element = cl.CustomElement(name="TurnStatus", props=dict(self.props))
        self.element.content = json.dumps(self.props)
        self.message = cl.Message(content="", elements=[self.element])
        cl.user_session.set("turn_status", self)

    async def send(self) -> None:
        await self.message.send()

    async def update(self, **changes: Any) -> None:
        changed = {
            key: val for key, val in changes.items() if self.props.get(key) != val
        }
        if not changed:
            return
        self.props.update(changed)
        if self.props["status"] in {"done", "error", "stopped", "paused"}:
            self.props["elapsed"] = max(
                0, (int(time.time() * 1000) - int(self.props["startedAt"])) / 1000
            )
        self.element.props = dict(self.props)
        self.element.content = json.dumps(self.props)
        await self.element.update()


class AutoApproveToggle:
    """Always-visible fixed Auto Approve switch (``AutoApproveToggle`` JSX).

    Rendered once at chat start as a single persistent message; the JSX
    element is pinned to the viewport by ``.orya-auto-approve`` CSS and
    updated in place on every toggle so no extra messages pile up.
    """

    def __init__(self, *, enabled: bool = False) -> None:
        self.props: dict[str, Any] = {"enabled": bool(enabled)}
        self.element = cl.CustomElement(
            name="AutoApproveToggle", props=dict(self.props)
        )
        self.element.content = json.dumps(self.props)
        self.message = cl.Message(content="", elements=[self.element])
        cl.user_session.set("auto_approve_toggle", self)

    async def send(self) -> None:
        await self.message.send()

    async def update(self, *, enabled: bool) -> None:
        value = bool(enabled)
        if self.props["enabled"] == value:
            return
        self.props["enabled"] = value
        self.element.props = dict(self.props)
        self.element.content = json.dumps(self.props)
        await self.element.update()


async def _sync_auto_approve_toggle(enabled: bool) -> None:
    """Update the pinned toggle element if this session has one."""
    toggle = cl.user_session.get("auto_approve_toggle")
    if isinstance(toggle, AutoApproveToggle):
        await toggle.update(enabled=enabled)


class CompletionReportCard:
    """Deterministic completion report card (changed files + summary)."""

    def __init__(self, report: dict[str, Any]) -> None:
        self.report = dict(report)
        self.props: dict[str, Any] = {
            "status": str(report.get("status") or "completed"),
            "statusLabel": str(report.get("status_label") or ""),
            "summary": str(report.get("summary") or ""),
            "files": list(report.get("files") or []),
            "checks": list(report.get("checks") or []),
            "remaining": list(report.get("remaining") or []),
            "stopReason": str(report.get("stop_reason") or ""),
            "actions": int(report.get("actions") or 0),
        }
        self.element = cl.CustomElement(name="CompletionReport", props=dict(self.props))
        self.element.content = json.dumps(self.props, ensure_ascii=False)
        self.message = cl.Message(content="", elements=[self.element])

    async def send(self) -> None:
        await self.message.send()


async def _show_completion_report(report: Any) -> CompletionReportCard | None:
    """Render a structured completion report card when the payload has one."""
    if not isinstance(report, dict) or not report:
        return None
    card = CompletionReportCard(report)
    await card.send()
    return card


async def _start_step(data: dict[str, Any]) -> ToolCard:
    """Send the Claude-style tool card for a ``tool_start`` frame."""
    card = ToolCard(data)
    await card.send()
    return card


async def _end_step(steps: dict[str, Any], data: dict[str, Any]) -> None:
    """Close the matching tool card for a ``tool_end`` frame (M-21 marker)."""
    step = steps.pop(str(data.get("run_id")), None)
    if step is None:
        step = await _start_step(data)
    output = preview(data.get("output"))
    step.output = output
    if isinstance(step, ToolCard):
        await step.update(
            output=output,
            status=str(data.get("status") or "ok"),
            durationMs=data.get("duration_ms"),
            fromCache=bool(data.get("from_cache")),
            error=str(data.get("error") or ""),
        )
    else:
        if data.get("from_cache"):
            step.name = f"{step.name} (cached)"  # M-21 cache-hit indicator
        await step.update()


async def _progress_step(steps: dict[str, Any], data: dict[str, Any]) -> None:
    """Render a P-05 ``tool_progress`` frame as an incremental progress bar."""
    run_id = str(data.get("run_id") or "")
    step = steps.get(run_id) if run_id else None
    tool = str(data.get("tool") or "tool")
    if step is None:
        step = next((s for s in steps.values() if s.name == tool), None)
    if step is None:
        step = await _start_step({"tool": tool, "args": None})
        steps[f"progress:{tool}"] = step

    progress = data.get("progress")
    ratio = float(progress) if isinstance(progress, (int, float)) else 0.0
    filled = max(0, min(10, round(ratio * 10)))
    bar = f"[{'#' * filled}{'.' * (10 - filled)}] {ratio:.0%}"
    message = str(data.get("message") or "")
    label = data.get("label")
    if label in ("partial", "final"):
        marker = str(label)
    else:
        marker = "final" if data.get("partial") is False else "partial"
    step.output = f"{bar} {message} ({marker})"
    if isinstance(step, ToolCard):
        await step.update(
            progress=ratio,
            progressMessage=message,
            progressLabel=marker,
        )
    else:
        await step.update()


async def _close_steps(steps: dict[str, Any], *, status: str = "ok") -> None:
    """Terminate tool cards/steps left open when a run ends, pauses or fails."""
    while steps:
        _, step = steps.popitem()
        if isinstance(step, ToolCard):
            await step.close(status)
        else:
            if not step.output:
                step.output = (
                    "(waiting for approval)"
                    if status == "paused"
                    else "(no output — run ended)"
                )
            await step.update()


async def _thinking_step() -> cl.Step:
    """Send a collapsible Claude-style «Thinking» step for reasoning tokens."""
    step = cl.Step(name="Thinking", type="llm", default_open=False, show_input=False)
    await step.send()
    return step


async def _plan_step(step: Any, data: dict[str, Any]) -> Any:
    """Render P-34 ``plan`` frames as one mutable plan step card."""
    entries = data.get("entries") or []
    lines = [
        f"- [{'x' if entry.get('status') == 'completed' else ' '}] "
        f"{entry.get('content', '')} "
        f"({entry.get('status', 'pending')}, {entry.get('priority', 'medium')})"
        for entry in entries
        if isinstance(entry, dict)
    ]
    output = "\n".join(lines) if lines else "(empty plan)"
    if step is None:
        step = cl.Step(name="plan", type="custom")
        step.output = output
        await step.send()
        return step
    step.output = output
    await step.update()
    return step


async def _budget_step(data: dict[str, Any]) -> None:
    """Show the A-13 cost-budget notice for a ``budget`` frame."""
    ratio = data.get("ratio")
    percent = f" ({float(ratio):.0%})" if isinstance(ratio, (int, float)) else ""
    model = data.get("model") or "fallback model"
    if data.get("warning"):
        headline = f"cost budget nearly exhausted{percent} — using {model}"
    else:
        headline = f"cost budget degrade{percent} — using {model}"
    step = cl.Step(name="cost budget", type="custom")
    step.output = headline
    await step.send()


def _plan_progress(data: dict[str, Any]) -> tuple[int, int]:
    """Count completed/total entries in a P-34 ``plan`` frame."""
    entries = [
        entry for entry in (data.get("entries") or []) if isinstance(entry, dict)
    ]
    done = sum(1 for entry in entries if entry.get("status") == "completed")
    return done, len(entries)


def _final_status(
    done: dict[str, Any], pending: PendingInterrupt | None, error: str
) -> str:
    """Map the terminal ``done`` frame to a status-bar state."""
    if error or done.get("status") == "error":
        return "error"
    if done.get("status") == "interrupted":
        return "waiting_permission" if pending is not None else "paused"
    if done.get("stop_reason"):
        return "stopped"
    return "done"


async def _render_events(
    reply: cl.Message,
    steps: dict[str, Any],
    lines: AsyncIterator[str],
    *,
    status: TurnStatus | None = None,
) -> tuple[dict[str, Any], PendingInterrupt | None, str]:
    """Render one SSE stream into ``reply``/``steps``/``status``.

    Returns ``(done_payload, pending_interrupt, error_detail)`` — the
    ``interrupt`` frame (or the ``pending_interrupt`` field of ``done``)
    supplies the payload for the M-16 ask-prompt, ``error`` frames
    accumulate into ``error_detail``. ``status`` (when given) is the live
    progress bar updated on every phase change.
    """
    done: dict[str, Any] = {}
    pending: PendingInterrupt | None = None
    error = ""
    streamed = False
    plan_step: Any = None
    thinking_step: Any = None
    tools_done = 0
    plan_done, plan_total = 0, 0

    if status is not None:
        await status.update(status="running")

    async for kind, data in iter_sse(lines):
        payload = data if isinstance(data, dict) else {}
        if kind == "thinking":
            text = str(payload.get("content") or "")
            if text:
                if thinking_step is None:
                    thinking_step = await _thinking_step()
                await thinking_step.stream_token(text)
                if status is not None:
                    await status.update(status="running", tool=None)
        elif kind == "token":
            text = (
                str(payload.get("content") or "")
                if isinstance(data, dict)
                else str(data)
            )
            if text:
                await reply.stream_token(text)
                streamed = True
                if status is not None:
                    await status.update(status="running", tool=None)
        elif kind == "tool_start":
            steps[str(payload.get("run_id"))] = await _start_step(payload)
            if status is not None:
                await status.update(
                    status="running",
                    tool=str(payload.get("tool") or "tool"),
                    toolsDone=tools_done,
                )
        elif kind == "tool_end":
            await _end_step(steps, payload)
            tools_done += 1
            if status is not None:
                await status.update(status="running", tool=None, toolsDone=tools_done)
        elif kind == "tool_progress":
            await _progress_step(steps, payload)
            if status is not None:
                await status.update(tool=str(payload.get("tool") or "tool"))
        elif kind == "interrupt":
            pending = _pending_from(payload)
            if status is not None:
                await status.update(
                    status="waiting_permission",
                    tool=pending.tool if pending else None,
                    toolsDone=tools_done,
                )
        elif kind == "plan":
            plan_step = await _plan_step(plan_step, payload)
            plan_done, plan_total = _plan_progress(payload)
            if status is not None:
                await status.update(planDone=plan_done, planTotal=plan_total)
        elif kind == "budget":
            await _budget_step(payload)
        elif kind == "error":
            error = str(payload.get("detail") if isinstance(data, dict) else data)
            if status is not None:
                await status.update(status="error", error=error)
        elif kind == "done":
            done = payload

    if not done:
        if status is not None:
            await status.update(
                status="error", error=error or "stream ended without a done event"
            )
        return {}, pending, error or "stream ended without a done event"
    if pending is None and done.get("status") == "interrupted":
        pending = _pending_from(done.get("pending_interrupt"))
    if done.get("status") == "ok" and not streamed:
        # Non-streaming models: the server falls back to the checkpointed
        # answer, so nothing is lost when no token frames arrived. The
        # deterministic report block is rendered as its own card below.
        fallback = str(done.get("reply") or "")
        report = done.get("report")
        if isinstance(report, dict):
            markdown = str(report.get("markdown") or "")
            if markdown and fallback.endswith(markdown):
                fallback = fallback[: -len(markdown)].rstrip()
        if fallback:
            await reply.stream_token(fallback)
    if done.get("status") == "error" and not error:
        error = "run failed"
    if status is not None:
        await status.update(
            status=_final_status(done, pending, error),
            tool=pending.tool
            if pending and done.get("status") == "interrupted"
            else None,
            toolsDone=tools_done,
            stopReason=str(done.get("stop_reason") or ""),
            error=error,
        )
    if done.get("status") == "ok" and not error:
        await _show_completion_report(done.get("report"))
    return done, pending, error


def _pending_from(payload: Any) -> PendingInterrupt | None:
    """Build a :class:`PendingInterrupt` from an ``interrupt`` payload."""
    if not isinstance(payload, dict) or not payload.get("tool"):
        return None
    return PendingInterrupt(
        tool=str(payload.get("tool")),
        args=dict(payload.get("args") or {}),
        reason=str(payload.get("reason") or ""),
    )


async def _stream(
    client: httpx.AsyncClient,
    path: str,
    body: dict[str, Any],
    reply: cl.Message,
    steps: dict[str, Any],
    *,
    status: TurnStatus | None = None,
) -> tuple[dict[str, Any], PendingInterrupt | None, str]:
    """POST one turn/resume and render its SSE stream (``?stream=true``)."""
    async with client.stream(
        "POST", path, params={"stream": "true"}, json=body
    ) as response:
        if response.status_code != 200:
            await response.aread()
            raise ApiError(f"{response.status_code}: {response.text}")
        return await _render_events(reply, steps, response.aiter_lines(), status=status)


# --- session lifecycle ------------------------------------------------------


async def _create_session(client: httpx.AsyncClient) -> tuple[str, bool]:
    """Create a session through ``POST /sessions`` (M-24).

    The UI's saved project (``settings.working_dir``) ships with the
    create call so a new session opens the last opened folder right away.

    Returns ``(thread_id, degraded)``. A database outage (503) falls back
    to a locally generated id — the stream path logs best-effort and the
    chat keeps working without persistence, exactly like the pre-M-24
    UI did.
    """
    settings = load_settings()
    payload: dict[str, Any] = {}
    if settings.working_dir:
        payload["working_dir"] = settings.working_dir
    response = await client.post("/sessions", json=payload)
    if response.status_code == 200:
        return str(response.json().get("session_id") or uuid.uuid4()), False
    if response.status_code == 503:
        logger.warning("session row not persisted (PostgreSQL?): using local id")
        return str(uuid.uuid4()), True
    raise ApiError(f"{response.status_code}: {response.text}")


async def _list_sessions(
    client: httpx.AsyncClient,
) -> list[dict[str, Any]] | None:
    """Session rows for the sidebar (``GET /sessions``); ``None`` on error."""
    try:
        response = await client.get("/sessions", params={"page": 1, "size": 10})
        response.raise_for_status()
        return list(response.json().get("items") or [])
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning("session list unavailable: %s", exc)
        return None


async def _load_history(client: httpx.AsyncClient, thread_id: str) -> bool:
    """Replay a session's messages into the chat from ``GET /sessions/{id}``.

    The session row itself is stashed in ``cl.user_session`` under
    ``session_row`` so the caller can adopt its project (working_dir).
    """
    response = await client.get(f"/sessions/{thread_id}")
    if response.status_code == 404:
        return False
    response.raise_for_status()
    session = response.json()
    cl.user_session.set("session_row", session)
    cl.user_session.set(
        "pending_interrupt",
        session.get("pending_interrupt")
        if isinstance(session.get("pending_interrupt"), dict)
        else None,
    )
    for entry in session.get("messages") or []:
        if entry.get("role") not in {"user", "assistant"}:
            continue
        text = entry.get("content")
        if text:
            await cl.Message(content=content_text(text)).send()
    # A pause survives a reload/session switch: reopen the Approve / Deny card
    # immediately so the run never looks silently stuck.
    pending = _pending_from(session.get("pending_interrupt"))
    if pending is not None:
        if load_settings().auto_approve:
            await _resume_from_action(
                cl.Action(name="auto_approve", payload={}), "allow"
            )
        else:
            await _show_pending_prompt(pending)
    return True


# --- /learn slash-command (M-26) ----------------------------------------------


def _learn_args(text: str) -> dict[str, Any]:
    """Parse ``/learn [name] [description]`` into a POST body (M-26).

    ``shlex`` honours quotes — ``/learn refactor_extract "Extract the
    function"`` yields ``pattern_name=refactor_extract`` and the quoted
    description; unbalanced quotes fall back to a plain split.
    """
    rest = text[len("/learn") :].strip()
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()
    body: dict[str, Any] = {}
    if tokens:
        body["pattern_name"] = tokens[0]
    if len(tokens) > 1:
        body["description"] = " ".join(tokens[1:])
    return body


async def _handle_learn(thread_id: str, text: str) -> None:
    """Run ``/learn`` against ``POST /sessions/{id}/learn`` (M-26).

    No confirmation prompt (BACKLOG6: ``/learn`` is an explicit user
    action) — the endpoint answer is rendered as the feedback line.
    """
    try:
        async with make_client() as client:
            response = await client.post(
                f"/sessions/{thread_id}/learn", json=_learn_args(text)
            )
    except httpx.HTTPError as exc:
        logger.exception("learn request failed (thread_id=%s)", thread_id)
        await cl.Message(
            content=(
                f"FastAPI server unreachable at `{api_url()}` ({exc}) — "
                "start it with `make dev` and retry."
            )
        ).send()
        return

    if response.status_code != 200:
        try:
            detail = str(response.json().get("detail") or response.text)
        except ValueError:
            detail = response.text
        await cl.Message(content=f"/learn failed: {detail}").send()
        return

    data = response.json()
    compacted = str(bool(data.get("compacted"))).lower()
    logger.info(
        "/learn captured %s -> %s (thread_id=%s)",
        data.get("learned_id"),
        data.get("file"),
        thread_id,
    )
    await cl.Message(
        content=(
            f"✅ Learned: `{data.get('learned_id')}` → {data.get('file')} "
            f"(compacted: {compacted})"
        )
    ).send()


# --- /memory slash-commands (M-27) -------------------------------------------


#: Usage hint for an unrecognised ``/memory`` subcommand.
_MEMORY_USAGE = (
    "Usage: `/memory` (show the L0 files), `/memory stats`, "
    "`/memory compact` — the `/memory/…` spellings work too."
)

#: Accepted subcommands per spelling (defaults to ``cat``).
_MEMORY_ACTIONS = {
    "": "cat",
    "cat": "cat",
    "show": "cat",
    "view": "cat",
    "stats": "stats",
    "compact": "compact",
}


def _memory_action(text: str) -> str | None:
    """Classify a ``/memory*`` command (M-27) — ``None`` when it is not one.

    Returns ``cat`` / ``stats`` / ``compact`` for ``/memory [sub]`` and
    ``/memory/{stats,compact}``, ``help`` for an unknown subcommand, and
    ``None`` for anything else (so the message still reaches the model).
    """
    token = text.split(maxsplit=1)[0]
    if token == "/memory":
        rest = text.split(maxsplit=2)
        sub = rest[1] if len(rest) > 1 else ""
    elif token.startswith("/memory/"):
        sub = token.split("/", 2)[2]
    else:
        return None
    return _MEMORY_ACTIONS.get(sub.lower(), "help")


async def _handle_memory(thread_id: str, action: str) -> None:
    """Run a ``/memory*`` command against the session-scoped endpoints (M-27)."""
    if action == "help":
        await cl.Message(content=_MEMORY_USAGE).send()
        return

    path = f"/sessions/{thread_id}/memory"
    if action in {"stats", "compact"}:
        path = f"{path}/{action}"
    try:
        async with make_client() as client:
            if action == "compact":
                response = await client.post(path)
            else:
                response = await client.get(path)
    except httpx.HTTPError as exc:
        logger.exception("memory %s request failed (thread_id=%s)", action, thread_id)
        await cl.Message(
            content=(
                f"FastAPI server unreachable at `{api_url()}` ({exc}) — "
                "start it with `make dev` and retry."
            )
        ).send()
        return

    if response.status_code != 200:
        try:
            detail = str(response.json().get("detail") or response.text)
        except ValueError:
            detail = response.text
        await cl.Message(content=f"/memory {action} failed: {detail}").send()
        return

    await cl.Message(content=_render_memory(action, response.json())).send()


def _render_memory(action: str, data: dict[str, Any]) -> str:
    """Render an endpoint payload as one Chainlit message."""
    if action == "stats":
        rows = [
            "| File | Size | Entries | Lines | Tokens | Last write |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for entry in data.get("files") or []:
            rows.append(
                f"| `{entry.get('name')}` | {entry.get('size_bytes')} B "
                f"| {entry.get('entries_count')} | {entry.get('line_count')} "
                f"| {entry.get('token_count')} | {entry.get('last_write_ts')} |"
            )
        rows.append("")
        rows.append(
            f"Total: **{data.get('total_size_bytes')} B** · last compacted: "
            f"{data.get('last_compacted') or 'never'}"
        )
        return "\n".join(rows)

    if action == "compact":
        rows = []
        for result in data.get("results") or []:
            if result.get("changed"):
                rows.append(
                    f"- `{result.get('file')}`: {result.get('before_bytes')} → "
                    f"{result.get('after_bytes')} B (kept {result.get('kept')}, "
                    f"archived {result.get('archived')})"
                )
            else:
                rows.append(
                    f"- `{result.get('file')}`: nothing to archive "
                    f"({result.get('kept')} kept)"
                )
        return f"✅ Compacted {data.get('total_archived')} entries:\n" + "\n".join(rows)

    return str(data.get("markdown") or "")


# --- «Open project» folder browser --------------------------------------------


def _browser_actions(data: dict[str, Any]) -> list[cl.Action]:
    """Action buttons for one ``GET /workspace/browse`` listing.

    Chainlit renders message actions as small grey ghost buttons, so the
    folder buttons carry a Lucide ``folder`` icon plus a tooltip with the
    full path — that is what makes the row read as a folder list instead
    of a wall of plain text. The three commands get their own icons
    (``arrow-up`` / ``folder-open`` / ``x``) to stay visually separate
    from the folders they act on.
    """
    actions = [
        cl.Action(
            name="open_project_nav",
            payload={"path": entry["path"]},
            label=str(entry["name"]),
            icon="folder",
            tooltip=str(entry["path"]),
        )
        for entry in data.get("dirs") or []
    ]
    parent = data.get("parent")
    if parent:
        actions.append(
            cl.Action(
                name="open_project_nav",
                payload={"path": parent},
                label=".. (up)",
                icon="arrow-up",
                tooltip=str(parent),
            )
        )
    actions.append(
        cl.Action(
            name="open_project_open",
            payload={"path": data.get("path")},
            label="Open this folder",
            icon="folder-open",
            tooltip=f"Select {data.get('path')} as this session's project",
        )
    )
    actions.append(
        cl.Action(name="open_project_cancel", payload={}, label="Cancel", icon="x")
    )
    return actions


def _browser_content(data: dict[str, Any]) -> str:
    """Message body above the folder buttons."""
    dirs = data.get("dirs") or []
    note = " (listing truncated)" if data.get("truncated") else ""
    plural = "" if len(dirs) == 1 else "s"
    count = f"\n\n{len(dirs)} folder{plural}" if dirs else ""
    empty = "\n\n_(no subfolders — open this folder or go up)_" if not dirs else ""
    current = str(data.get("path") or "")
    opened = load_settings().working_dir
    if opened and Path(opened).expanduser() == Path(current):
        state = f"✅ Opened project: `{opened}`"
    elif opened:
        state = f"Opened project: `{opened}` (not this folder)"
    else:
        state = "Opened project: none — the server cwd is used until one is opened"
    return (
        f"📁 **Open project** — pick a folder{note}:\n\n"
        f"`{current}`{count}{empty}\n\n"
        f"{state}. Folder buttons only **navigate**; press "
        "**Open this folder** to actually select it."
    )


async def _browse(path: str | None = None) -> dict[str, Any] | None:
    """Fetch one directory listing; ``None`` after an error message."""
    try:
        async with make_client() as client:
            params = {"path": path} if path else {}
            response = await client.get("/workspace/browse", params=params)
    except httpx.HTTPError as exc:
        logger.exception("browse request failed (path=%s)", path)
        await cl.Message(
            content=(
                f"FastAPI server unreachable at `{api_url()}` ({exc}) — "
                "start it with `make dev` and retry."
            )
        ).send()
        return None
    if response.status_code != 200:
        try:
            detail = str(response.json().get("detail") or response.text)
        except ValueError:
            detail = response.text
        await cl.Message(content=f"Cannot open `{path}`: {detail}").send()
        return None
    return response.json()


def _browser_lock() -> asyncio.Lock:
    """Per-session lock serialising writes to the picker message.

    Two quick clicks on «Open project» run their callbacks concurrently:
    without the lock the second one could ``update()`` a message whose
    ``send()`` has not landed yet. Claiming the session slot before the
    first ``await`` already guarantees a single message — the lock makes
    the writes land in order.
    """
    lock = cl.user_session.get("project_browser_lock")
    if lock is None:
        lock = asyncio.Lock()
        cl.user_session.set("project_browser_lock", lock)
    return lock


async def _show_browser(data: dict[str, Any]) -> None:
    """Show the listing in **one** message: reuse it, update in place.

    A fresh ``cl.Message`` is sent only on the first open — every later
    click on «Open project» (and every navigation step) rewrites the
    message stored under ``project_browser``, so the chat never piles up
    picker windows whose stale buttons drive some *other* message.
    """
    content = _browser_content(data)
    actions = _browser_actions(data)
    async with _browser_lock():
        message = cl.user_session.get("project_browser")
        if message is None:
            message = cl.Message(content=content, actions=actions)
            # Claim the slot before awaiting so a second click reuses it.
            cl.user_session.set("project_browser", message)
            await message.send()
            return
        # The client *appends* every `action` event and only drops buttons
        # on `remove_action` — rewriting `message.actions` alone would
        # stack a second copy of the folder buttons under the message.
        await message.remove_actions()
        message.content = content
        message.actions = actions
        await message.update()


async def _update_browser(content: str) -> None:
    """Replace the browser message with ``content`` (no buttons)."""
    async with _browser_lock():
        message = cl.user_session.get("project_browser")
        if message is None:
            await cl.Message(content=content).send()
            return
        await message.remove_actions()  # see _show_browser — buttons are sticky
        message.content = content
        message.actions = []
        await message.update()


async def _apply_project(
    path: str,
    *,
    show_confirmation: bool = True,
    reset_panel_baseline: bool = False,
    report_error: Callable[[str], Awaitable[None]] | None = None,
) -> str | None:
    """Open ``path``: persist it on the session row + save as UI default.

    A project is selected only when the API confirms the patch. A network
    failure or an unexpected status keeps the old default and says so —
    the UI must never report a project the server does not know about.
    A 400 (bad path) keeps both the old default and the old session row.
    Returns the opened path, or ``None`` when nothing was opened.

    ``report_error`` lets a caller show the failure where the user clicked
    (the JSX picker renders it inline); without it the legacy folder-browser
    message is rewritten.
    """

    async def _fail(message: str) -> None:
        if report_error is None:
            await _update_browser(message)
        else:
            await report_error(message)

    thread_id = cl.user_session.get("thread_id")
    resolved = path
    if thread_id:
        try:
            async with make_client() as client:
                response = await client.patch(
                    f"/sessions/{thread_id}", json={"working_dir": path}
                )
        except httpx.HTTPError as exc:
            logger.warning(
                "project open not persisted (thread_id=%s): %s", thread_id, exc
            )
            await _fail(
                f"Project **not opened** — cannot reach the API: {exc}. "
                "The folder was not selected; retry."
            )
            return None
        if response.status_code == 400:
            try:
                detail = str(response.json().get("detail") or response.text)
            except ValueError:
                detail = response.text
            await _fail(f"Cannot open `{path}`: {detail}")
            return None
        if response.status_code == 200:
            row = response.json()
            cl.user_session.set("session_row", row)
            resolved = str(row.get("working_dir") or path)
        else:
            logger.warning(
                "project open: unexpected status %s (thread_id=%s)",
                response.status_code,
                thread_id,
            )
            await _fail(
                f"Project **not opened** — the API returned {response.status_code}."
            )
            return None
    settings = load_settings()
    settings.working_dir = resolved
    save_settings(settings)
    # Re-render both panels so the dialog and the sidebar show the opened
    # project. The server-initiated ChatSettings.send() goes to an
    # uncontrolled TextInput — an already-open dialog can still display the
    # *previous* value. Keep the baseline pointing at that client-side value
    # so the next Confirm is recognised as stale (and cannot wipe the new
    # project), while a first render (no baseline yet) adopts the new one.
    baseline = cl.user_session.get("panel_working_dir")
    await _resend_settings_panel(
        settings, agent_mode=_mode_from_row(cl.user_session.get("session_row"))
    )
    if baseline is not None and not reset_panel_baseline:
        cl.user_session.set("panel_working_dir", baseline)
    await _show_sidebar()
    logger.info("project opened: %s (thread_id=%s)", resolved, thread_id)
    if show_confirmation:
        await _update_browser(f"✅ Project opened: `{resolved}`")
    return resolved


_PICKER_HINT = (
    "📁 **Open project** — browse to a folder, then press **Open this folder**."
)


def _picker_props(
    data: dict[str, Any], opened: str | None = None, *, error: str = ""
) -> dict[str, Any]:
    """JSON-only props of the JSX card (never file contents)."""
    return {
        "path": str(data.get("path") or ""),
        "parent": data.get("parent"),
        "dirs": data.get("dirs") or [],
        "truncated": bool(data.get("truncated")),
        "opened": opened if opened is not None else (load_settings().working_dir or ""),
        "error": error,
    }


async def _show_folder_picker(
    data: dict[str, Any], *, opened: str | None = None, error: str = ""
) -> None:
    """Create or update the JSX folder card; one message/element per session.

    The card reuses a single message: navigating rewrites its element in
    place, and reopening after a pick (the «Change project» action) swaps a
    fresh element back into the same message instead of stacking a second
    window below the confirmation.
    """
    props = _picker_props(data, opened, error=error)
    cl.user_session.set("folder_picker_data", data)
    async with _browser_lock():
        message = cl.user_session.get("folder_picker_msg")
        element = cl.user_session.get("folder_picker_el")
        created = element is None
        if created:
            element = cl.CustomElement(name="FolderPicker", props=props)
            # Claim the slot before awaiting so a second click reuses it.
            cl.user_session.set("folder_picker_el", element)
        else:
            element.props = props
            # CustomElement.update() re-sends its frozen content, so keep both.
            element.content = json.dumps(props)
        if message is None:
            message = cl.Message(content=_PICKER_HINT, elements=[element])
            cl.user_session.set("folder_picker_msg", message)
            await message.send()
            return
        if created:
            # Reopened after a pick/cancel: re-attach the element in place.
            if message.actions:
                await message.remove_actions()  # the «Change project» button
            message.content = _PICKER_HINT
            message.actions = []
            message.elements = [element]
            await message.update()
            return
        await element.update()


async def _collapse_folder_picker(content: str, *, change_action: bool = False) -> None:
    """Fold the picker into one line of text in the same message.

    Removes the card (so the folder window cannot hang in the chat) and
    rewrites its message to ``content``. A successful pick keeps a
    «Change project» action next to the confirmation.
    """
    async with _browser_lock():
        element = cl.user_session.get("folder_picker_el")
        message = cl.user_session.get("folder_picker_msg")
        if element is not None:
            await element.remove()
        cl.user_session.set("folder_picker_el", None)
        cl.user_session.set("folder_picker_data", None)
        actions: list[cl.Action] = []
        if change_action:
            actions.append(
                cl.Action(
                    name="open_project",
                    payload={},
                    label="Change project",
                    icon="folder",
                )
            )
        if message is None:
            await cl.Message(content=content, actions=actions).send()
            return
        if message.actions:
            await message.remove_actions()
        message.content = content
        message.actions = actions
        # Do not re-send the removed element on update.
        message.elements = []
        await message.update()


@cl.action_callback("picker_nav")
async def on_picker_nav(action: cl.Action) -> None:
    """JSX card: browse into a folder (no project is opened)."""
    path = str(action.payload.get("path") or "")
    if not path:
        return
    data = await _browse(path)
    if data is not None:
        await _show_folder_picker(data)


@cl.action_callback("picker_open")
async def on_picker_open(action: cl.Action) -> None:
    """JSX card: open the displayed folder and fold the picker away."""
    path = str(action.payload.get("path") or "")
    if not path:
        await cl.Message(
            content="Cannot open a project: no folder was selected."
        ).send()
        return
    data = cl.user_session.get("folder_picker_data") or {"path": path}

    async def _report_error(message: str) -> None:
        await _show_folder_picker(data, error=message)

    opened = await _apply_project(
        path,
        show_confirmation=False,
        reset_panel_baseline=True,
        report_error=_report_error,
    )
    if opened is None:
        return
    await _collapse_folder_picker(f"✅ Project opened: `{opened}`", change_action=True)


@cl.action_callback("picker_cancel")
async def on_picker_cancel(action: cl.Action) -> None:
    """JSX card: fold the picker into a one-line cancellation."""
    await _collapse_folder_picker("Open project cancelled.")


@cl.action_callback("open_project")
async def on_open_project(action: cl.Action) -> None:
    """Sidebar button: open the JSX folder picker at the current project."""
    data = await _browse()
    if data is not None:
        await _show_folder_picker(data)


@cl.action_callback("open_project_nav")
async def on_open_project_nav(action: cl.Action) -> None:
    """Browser button: re-list at the clicked directory (in-place update)."""
    path = str(action.payload.get("path") or "")
    data = await _browse(path)
    if data is None:
        return
    await _show_browser(data)


@cl.action_callback("open_project_open")
async def on_open_project_open(action: cl.Action) -> None:
    """Browser button: open the folder the listing is at."""
    path = str(action.payload.get("path") or "")
    if path:
        await _apply_project(path)


@cl.action_callback("open_project_cancel")
async def on_open_project_cancel(action: cl.Action) -> None:
    """Browser button: dismiss the picker."""
    await _update_browser("Open project cancelled.")


async def _handle_open(text: str) -> None:
    """``/open [path]`` — slash-command twin of the folder picker."""
    path = text[len("/open") :].strip()
    if path:
        await _apply_project(path)
        return
    data = await _browse()
    if data is not None:
        await _show_folder_picker(data)


# --- persistent permission prompt --------------------------------------------


#: Persistent card actions (distinct from ``cl.AskActionMessage`` names).
_RESUME_DECISIONS = {
    "orya_approve": "allow",
    "orya_deny": "deny",
    "orya_always": "always",
}


def _permission_prompt_lock() -> asyncio.Lock:
    """Per-session lock serialising writes to the permission card."""
    lock = cl.user_session.get("permission_prompt_lock")
    if lock is None:
        lock = asyncio.Lock()
        cl.user_session.set("permission_prompt_lock", lock)
    return lock


def _permission_prompt_actions() -> list[cl.Action]:
    """Approve / Deny / Always buttons of the persistent permission card."""
    return [
        cl.Action(
            name="orya_approve",
            payload={"value": "approve"},
            label="Approve",
            icon="check",
        ),
        cl.Action(
            name="orya_deny",
            payload={"value": "deny"},
            label="Deny",
            icon="x",
        ),
        cl.Action(
            name="orya_always",
            payload={"value": "always"},
            label="Approve & don't ask again",
            icon="check-check",
            tooltip="Allow this tool for the rest of the session",
        ),
    ]


def _permission_prompt_text(pending: PendingInterrupt) -> str:
    """Message body of the persistent pause card."""
    return (
        "⏸ **Run paused — waiting for permission** "
        "(nothing is executing right now).\n\n" + format_prompt(pending)
    )


async def _show_pending_prompt(pending: PendingInterrupt) -> cl.Message:
    """Show (or update in place) the clickable permission card for ``pending``."""
    content = _permission_prompt_text(pending)
    actions = _permission_prompt_actions()
    async with _permission_prompt_lock():
        message = cl.user_session.get("permission_prompt_msg")
        if message is None:
            message = cl.Message(content=content, actions=actions)
            cl.user_session.set("permission_prompt_msg", message)
            await message.send()
            return message
        await message.remove_actions()
        message.content = content
        message.actions = actions
        await message.update()
        return message


async def _dismiss_pending_prompt(
    content: str = "✅ Permission decision recorded.",
) -> None:
    """Remove the buttons from the pause card once a decision was sent."""
    async with _permission_prompt_lock():
        message = cl.user_session.get("permission_prompt_msg")
        if message is None:
            return
        if message.actions:
            await message.remove_actions()
        message.content = content
        message.actions = []
        await message.update()
        cl.user_session.set("permission_prompt_msg", None)


async def _resume_from_action(action: cl.Action, decision: str) -> None:
    """Resume a paused run from a click on the persistent permission card."""
    thread_id = cl.user_session.get("thread_id")
    if not thread_id:
        await cl.Message(content=_SESSION_HINT).send()
        return
    pending = _pending_from(cl.user_session.get("pending_interrupt"))
    if pending is None:
        row = await _session_row() or {}
        pending = _pending_from(row.get("pending_interrupt"))
    if pending is None:
        await cl.Message(content="No pending permission — nothing to resume.").send()
        return

    await _dismiss_pending_prompt()
    overrides = settings_payload(load_settings())
    status = TurnStatus(mode=_mode_from_row(cl.user_session.get("session_row")))
    await status.send()
    reply = cl.Message(content="")
    steps: dict[str, Any] = {}
    try:
        async with make_client() as client:
            done, next_pending, error = await _stream(
                client,
                f"/sessions/{thread_id}/resume",
                {**overrides, "decision": decision},
                reply,
                steps,
                status=status,
            )
            if done.get("degraded"):
                await _send_degraded_warning()
            _store_pending(
                next_pending if done.get("status") == "interrupted" else None
            )
            await _close_steps(
                steps, status="paused" if done.get("status") == "interrupted" else "ok"
            )
            if next_pending is not None and done.get("status") == "interrupted":
                await _show_pending_prompt(next_pending)
                return
            if error or done.get("status") == "error":
                await cl.Message(
                    content=f"Run failed: {error or 'unknown error'}"
                ).send()
                return
            if reply.content:
                await reply.send()
    except ApiError as exc:
        await _close_steps(steps)
        await status.update(status="error", error=str(exc))
        await cl.Message(content=f"Run failed: {exc}").send()
    except httpx.HTTPError as exc:
        await _close_steps(steps)
        await status.update(status="error", error=str(exc))
        await cl.Message(
            content=(
                f"FastAPI server unreachable at `{api_url()}` ({exc}) - "
                "start it with `make dev` and retry."
            )
        ).send()


@cl.action_callback("orya_approve")
async def on_permission_approve(action: cl.Action) -> None:
    """Persistent permission card: allow the pending tool call once."""
    await _resume_from_action(action, _RESUME_DECISIONS["orya_approve"])


@cl.action_callback("orya_deny")
async def on_permission_deny(action: cl.Action) -> None:
    """Persistent permission card: refuse the pending tool call."""
    await _resume_from_action(action, _RESUME_DECISIONS["orya_deny"])


@cl.action_callback("orya_always")
async def on_permission_always(action: cl.Action) -> None:
    """Persistent permission card: allow and remember the tool in this session."""
    await _resume_from_action(action, _RESUME_DECISIONS["orya_always"])


def _auto_approve_value(raw: Any, current: bool) -> bool:
    """Normalize a toggle payload (``None`` flips the current value)."""
    if raw is None:
        return not current
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(raw)


@cl.action_callback("auto_approve_toggle")
async def on_auto_approve_toggle(action: cl.Action) -> None:
    """Toggle Auto Approve from the pinned flag (persisted in settings.json)."""
    settings = load_settings()
    enabled = _auto_approve_value(
        (action.payload or {}).get("value"), settings.auto_approve
    )
    settings.auto_approve = enabled
    save_settings(settings)
    await _sync_auto_approve_toggle(enabled)
    await _show_sidebar()
    note = (
        "Auto Approve **ON** — actions are approved automatically "
        "(hard deny rules and read-only modes still apply)."
        if enabled
        else "Auto Approve **OFF** — destructive actions ask for approval again."
    )
    if enabled:
        pending = _pending_from(cl.user_session.get("pending_interrupt"))
        if pending is None:
            pending = _pending_from(
                (await _session_row() or {}).get("pending_interrupt")
            )
        if pending is not None:
            await cl.Message(content=f"{note} Resuming the pending call…").send()
            await _resume_from_action(action, "allow")
            return
    await cl.Message(content=note).send()


# --- handlers ----------------------------------------------------------------


@cl.on_chat_start
async def on_chat_start() -> None:
    """Create the session through FastAPI and render the M-17 panels."""
    try:
        async with make_client() as client:
            thread_id, degraded = await _create_session(client)
    except (httpx.HTTPError, ApiError) as exc:
        logger.error("cannot start a session: %s", exc)
        await cl.Message(
            content=(
                f"FastAPI server unreachable at `{api_url()}` — the chat "
                "cannot start. Run the API (`make dev`) and reload, or set "
                "`ORYA_API_URL` to its address."
            )
        ).send()
        return

    cl.user_session.set("thread_id", thread_id)
    _store_pending(None)
    logger.info(
        "Chainlit session started: thread_id=%s degraded=%s", thread_id, degraded
    )

    if degraded:
        await cl.Message(
            content=(
                "PostgreSQL is unavailable — this session is kept in memory "
                "only (no resume after a restart)."
            )
        ).send()

    settings = load_settings()
    await AutoApproveToggle(enabled=settings.auto_approve).send()
    await _show_sidebar()
    await _show_settings_panel(settings)
    # Skills browser (B-07/B-19) is opt-in: it opens on ``/skills``, not
    # at every chat start (Chainlit 2.x has no per-message widgets).


async def _session_row() -> dict[str, Any] | None:
    """Read the authoritative session row from ``GET /sessions/{id}`` (P-42).

    Cached in ``cl.user_session`` under ``session_row`` for callers that need
    other fields of the same response; ``None`` when there is no session or
    the API could not be reached (callers then fall back to safe defaults).
    """
    thread_id = cl.user_session.get("thread_id")
    if not thread_id:
        return None
    try:
        async with make_client() as client:
            response = await client.get(f"/sessions/{thread_id}")
            if response.status_code != 200:
                return None
            row = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(row, dict):
        return None
    cl.user_session.set("session_row", row)
    return row


async def _session_project() -> tuple[bool, str | None]:
    """Authoritative project of the current session from ``GET /sessions/{id}``.

    ``(False, None)`` means the row could not be read; callers then fall back
    to the local UI default. An explicit ``working_dir: null`` is a real
    answer: this session has no project open.
    """
    row = await _session_row()
    if row is None or "working_dir" not in row:
        return False, None
    value = row["working_dir"]
    return True, str(value) if value else None


def _mode_from_row(row: dict[str, Any] | None) -> str:
    """Normalize ``agent_mode`` from a session row; ``build`` on missing/bad data."""
    if not isinstance(row, dict):
        return DEFAULT_AGENT_MODE
    try:
        return normalize_agent_mode(row.get("agent_mode"))
    except ValueError:
        logger.warning("unknown agent_mode in session row: %r", row.get("agent_mode"))
        return DEFAULT_AGENT_MODE


async def _session_agent_mode() -> str:
    """Authoritative agent mode of the current session (P-42), ``build`` fallback.

    The server owns the mode; the UI only displays and PATCHes it. An
    unreachable API (or an unexpected value) degrades to ``build`` instead of
    leaking a mode from another session.
    """
    return _mode_from_row(await _session_row())


async def _show_sidebar() -> None:
    """Session switcher + «Open project» button (M-17, folder browser).

    Chainlit 2.x renders only ``InputWidget`` instances inside
    ``ChatSettings`` (dict-style panels were silently dropped and showed
    nothing), so the session list travels as a regular message with
    ``cl.Action`` buttons instead. The project line reports the folder
    the tools currently resolve against (blank = the server's cwd).

    Like the folder picker, the sidebar lives in a **single** message:
    ``on_new_session`` / ``on_switch_session`` rewrite it in place instead
    of sending a new one, or every session switch would stack another
    sidebar (with buttons that still act on the old list).
    """
    settings = load_settings()
    row = await _session_row()
    if row is not None and "working_dir" in row:
        stored = row["working_dir"]
        project = str(stored) if stored else "(server cwd)"
    else:
        project = settings.working_dir or "(server cwd)"
    mode = _mode_from_row(row)
    mode_label = next(
        (
            f"{info['label'].lower()} (read-only)"
            if info["read_only"]
            else info["label"].lower()
            for info in modes_info()
            if info["id"] == mode
        ),
        mode,
    )
    actions: list[cl.Action] = [
        cl.Action(name="new_session", payload={"thread_id": None}, label="New session"),
        cl.Action(name="open_project", payload={}, label="Open project"),
    ]
    sessions = await _list_sessions(make_client()) or []
    for session in sessions:
        session_id = str(session.get("session_id") or "")
        if not session_id:
            continue
        label = str(session.get("title") or session_id[:8])
        actions.append(
            cl.Action(
                name="switch_session",
                payload={"thread_id": session_id},
                label=label,
            )
        )
    content = (
        "**Sessions** — pick one or start a new session.\n\n"
        f"Project: `{project}`\n\nMode: {mode_label}\n\n"
        f"Auto Approve: {'ON' if settings.auto_approve else 'OFF'}"
    )
    message = cl.user_session.get("sidebar_message")
    if message is None:
        message = cl.Message(content=content, actions=actions)
        cl.user_session.set("sidebar_message", message)  # before await
        await message.send()
        return
    # The client appends `action` events by id-less push, so the buttons
    # being replaced have to be removed explicitly or they stack.
    await message.remove_actions()
    message.content = content
    message.actions = actions
    await message.update()


def _merge_working_dir(
    current: str | None, incoming: str | None, rendered: str | None
) -> str | None:
    """Resolve the Working directory of a settings Confirm (stale-field guard).

    ``rendered`` is the value the panel displayed when it was last sent
    (``None`` = the panel was never rendered this session → trust the form).
    A Confirm whose field still equals that value did not edit it, so when
    the saved project changed underneath (the folder browser / ``/open``
    re-saved it after the panel was built), keep the saved project instead
    of letting the stale field wipe it — new sessions would otherwise
    inherit ``None`` and fall back to the server cwd («project by default»).
    """
    if rendered is None:
        return incoming
    if (incoming or "") == rendered and (current or "") != rendered:
        return current
    return incoming


async def _persist_working_dir(working_dir: str | None) -> bool:
    """PATCH the current session's project; False when it was not applied.

    A 400 (invalid path) and a network/database failure both mean the server
    did not open the project, so the caller must keep the previous default.
    A pre-chat Confirm with no session yet is remembered locally and shipped
    when the session is created.
    """
    thread_id = cl.user_session.get("thread_id")
    if not thread_id:
        return True  # no session yet (unit tests / pre-chat Confirm)
    try:
        async with make_client() as client:
            response = await client.patch(
                f"/sessions/{thread_id}", json={"working_dir": working_dir}
            )
    except httpx.HTTPError as exc:
        logger.warning("project patch not persisted (thread_id=%s): %s", thread_id, exc)
        await cl.Message(
            content=f"Project **not opened** — cannot reach the API: {exc}"
        ).send()
        return False
    if response.status_code == 400:
        try:
            detail = str(response.json().get("detail") or response.text)
        except ValueError:
            detail = response.text
        await cl.Message(content=f"Cannot open `{working_dir}`: {detail}").send()
        return False
    if response.status_code != 200:
        logger.warning(
            "project patch: unexpected status %s (thread_id=%s)",
            response.status_code,
            thread_id,
        )
    return True


async def _persist_agent_mode(mode: str) -> bool:
    """PATCH the current session's agent mode (P-42); False when not applied.

    Only ``{"agent_mode": mode}`` is sent — a partial PATCH never touches the
    open project. On failure the server's mode stays unchanged, so the caller
    must keep the previous value in the panel and the sidebar.
    """
    thread_id = cl.user_session.get("thread_id")
    if not thread_id:
        return True  # no session yet (unit tests / pre-chat Confirm)
    try:
        async with make_client() as client:
            response = await client.patch(
                f"/sessions/{thread_id}", json={"agent_mode": mode}
            )
    except httpx.HTTPError as exc:
        logger.warning("agent mode patch failed (thread_id=%s): %s", thread_id, exc)
        await cl.Message(
            content=f"Agent Mode **not switched** — cannot reach the API: {exc}"
        ).send()
        return False
    if response.status_code != 200:
        try:
            detail = str(response.json().get("detail") or response.text)
        except ValueError:
            detail = response.text
        logger.warning(
            "agent mode patch: status %s (thread_id=%s)",
            response.status_code,
            thread_id,
        )
        await cl.Message(content=f"Agent Mode **not switched**: {detail}").send()
        return False
    try:
        row = response.json()
    except ValueError:
        row = None
    if isinstance(row, dict):
        cl.user_session.set("session_row", row)
    return True


def _settings_from_payload(
    settings_data: dict, *, current: UISettings | None = None
) -> UISettings:
    """Build a transient ``UISettings`` from a settings-panel payload.

    Keys are the widget ids created by :func:`_show_settings_panel`
    (``Provider`` / ``Model`` / ``Permission Mode`` / ``Auto Approve`` /
    ``Allow List`` / ``Working directory``), exactly as the panel shows them —
    including edits the user has not confirmed yet. The result is *not*
    persisted: :func:`on_settings_edit` keeps it transient,
    :func:`on_settings_update` saves it. A partial payload (e.g. older tests
    or a targeted widget update) keeps ``current.auto_approve``.
    """
    raw_provider = settings_data.get("Provider")
    allow_list = str(settings_data.get("Allow List") or "")
    working_dir = str(settings_data.get("Working directory") or "").strip()
    raw_auto = settings_data.get("Auto Approve")
    return UISettings(
        provider=None if raw_provider in (None, "", "Auto") else str(raw_provider),
        model=settings_data.get("Model"),
        permission_mode=settings_data.get("Permission Mode"),
        allow_list=[line.strip() for line in allow_list.split("\n") if line.strip()],
        working_dir=working_dir or None,
        auto_approve=(
            _auto_approve_value(raw_auto, current.auto_approve)
            if raw_auto is not None
            else (current.auto_approve if current is not None else False)
        ),
    )


async def _resend_settings_panel(
    settings: UISettings, *, agent_mode: str | None = None
) -> None:
    """Re-render the panel without moving the client-side stale-guard baselines.

    ``ChatSettings.send()`` goes to uncontrolled widgets: an already-open
    dialog can keep showing the previously submitted values, so a
    server-initiated re-render must not re-baseline them (see the
    open-project race in :func:`_apply_project`).
    """
    baseline_dir = cl.user_session.get("panel_working_dir")
    baseline_mode = cl.user_session.get("panel_agent_mode")
    baseline_auto = cl.user_session.get("panel_auto_approve")
    await _show_settings_panel(settings, agent_mode=agent_mode)
    if baseline_dir is not None:
        cl.user_session.set("panel_working_dir", baseline_dir)
    if baseline_mode is not None:
        cl.user_session.set("panel_agent_mode", baseline_mode)
    if baseline_auto is not None:
        cl.user_session.set("panel_auto_approve", baseline_auto)


async def _show_settings_panel(
    settings: UISettings, *, agent_mode: str | None = None
) -> None:
    """Settings panel: provider, model, permission mode, allow-list, workspace, mode.

    Chainlit 2.x requires real ``InputWidget`` objects; a ``Select`` takes
    its default through ``initial_value`` (``initial`` is overwritten by
    the widget's own ``__post_init__``).

    The Model combobox depends on the Provider one: its values come from
    ``model_choices(provider)``. Chainlit has no dependent selects, so the
    panel re-sends itself whenever the provider changes — from
    :func:`on_settings_edit` (live, while the dialog is open) and from
    :func:`on_settings_update` (on Confirm). The provider the current panel
    was built with is remembered as ``panel_provider`` so the edit handler
    can tell a real provider change from an unrelated keystroke.

    ``Agent Mode`` is session-scoped (P-42): its initial value comes from the
    server row (``GET /sessions/{id}``), never from ``settings.json``. The
    mode this panel displays is remembered as ``panel_agent_mode`` so a
    Confirm can tell a real mode change from a stale, untouched field.
    """
    providers = provider_choices()
    provider = settings.provider if settings.provider in providers else None
    choices = model_choices(provider) or ["default"]
    if settings.model in choices:
        model_initial: str | None = settings.model
    elif provider is not None:
        model_initial = choices[0]  # align with the on_settings_update reset
    else:
        model_initial = None  # «Auto» — the config default may differ
    mode = (
        _mode_from_row({"agent_mode": agent_mode})
        if agent_mode is not None
        else await _session_agent_mode()
    )
    infos = modes_info()
    widgets: list[Any] = [
        Select(
            id="Provider",
            label="Provider («Auto» = config/env default)",
            values=providers,
            initial_value=provider or "Auto",
        ),
        Select(
            id="Model",
            label="Model",
            values=choices,
            initial_value=model_initial,
        ),
        Select(
            id="Permission Mode",
            label="Permission Mode",
            values=["strict", "permissive", "auto"],
            initial_value=settings.permission_mode or "strict",
        ),
        Switch(
            id="Auto Approve",
            label="Auto Approve (approve all actions by default)",
            initial=settings.auto_approve,
            tooltip=(
                "Approves every permission prompt automatically; hard deny "
                "rules and read-only agent modes still apply."
            ),
        ),
        Select(
            id="Agent Mode",
            label="Agent Mode (plan / architect are read-only)",
            values=[info["id"] for info in infos],
            initial_value=mode,
            tooltip="Session mode; plan / architect are read-only.",
            description=" · ".join(
                f"{info['label']}: {info['description']}" for info in infos
            ),
        ),
        TextInput(
            id="Allow List",
            label="Allow List (newline-separated patterns)",
            initial="\n".join(settings.allow_list),
            multiline=True,
        ),
        TextInput(
            id="Working directory",
            label="Working directory (project to open; blank = server cwd)",
            initial=settings.working_dir or "",
        ),
        TextInput(
            id="Slash Commands",
            label="Slash commands (informational; type one in chat)",
            initial="\n".join(
                item["usage"] for item in get_slash_registry().describe()
            ),
            multiline=True,
        ),
    ]
    # Remember the provider this panel was built with: the edit handler
    # compares against it to decide whether the Model list must refresh.
    cl.user_session.set("panel_provider", provider)
    # …and the Working directory value it displays: on_settings_update
    # compares the Confirm payload against it to tell a stale field (the
    # project was opened via the folder browser after this render) from a
    # real edit, so an untouched field never wipes the opened project.
    cl.user_session.set("panel_working_dir", settings.working_dir or "")
    cl.user_session.set("panel_agent_mode", mode)
    cl.user_session.set("panel_auto_approve", settings.auto_approve)
    await cl.ChatSettings(widgets).send()


@cl.on_settings_update
async def on_settings_update(settings_data: dict) -> None:
    """Persist the settings panel (applied on the next request, M-24).

    Keys are the widget ids sent by :func:`_show_settings_panel`.
    A changed Provider re-sends the panel so the Model combobox only
    lists that provider's models; a model left over from another
    provider is reset to the first valid choice so the payload always
    matches what the dropdown shows.
    """
    settings = load_settings()
    previous = settings.to_dict()
    previous_provider = settings.provider
    previous_working_dir = settings.working_dir
    saved_auto_approve = settings.auto_approve
    payload = _settings_from_payload(settings_data, current=settings)
    settings.provider = payload.provider
    settings.model = payload.model
    if settings.provider is not None:
        choices = model_choices(settings.provider) or ["default"]
        if settings.model not in choices:
            settings.model = choices[0]
    settings.permission_mode = payload.permission_mode
    settings.allow_list = payload.allow_list
    # Auto Approve stale-field guard (same pattern as Agent Mode): an
    # untouched Switch in a stale dialog must not undo a toggle made on the
    # pinned flag while the dialog was open.
    raw_auto = settings_data.get("Auto Approve")
    baseline_auto = cl.user_session.get("panel_auto_approve")
    if raw_auto is not None:
        selected_auto = _auto_approve_value(raw_auto, saved_auto_approve)
        settings.auto_approve = (
            selected_auto
            if baseline_auto is None or selected_auto != bool(baseline_auto)
            else saved_auto_approve
        )
    # A Confirm whose Working directory still equals the last-rendered value
    # did not edit the field — never let it wipe a project opened since.
    settings.working_dir = _merge_working_dir(
        settings.working_dir,
        payload.working_dir,
        cl.user_session.get("panel_working_dir"),
    )
    if settings.working_dir != previous_working_dir:
        if not await _persist_working_dir(settings.working_dir):
            # API rejected the path — keep the project that was already open.
            settings.working_dir = previous_working_dir
    if settings.to_dict() != previous:
        save_settings(settings)
    if settings.auto_approve != saved_auto_approve:
        await _sync_auto_approve_toggle(settings.auto_approve)
        await _show_sidebar()

    # Agent Mode (P-42) is session-scoped on the server, with the same
    # stale-field guard as Working directory: only a Confirm whose selected
    # mode differs from the last-rendered baseline is an explicit edit.
    raw_mode = settings_data.get("Agent Mode")
    baseline_mode = cl.user_session.get("panel_agent_mode")
    if baseline_mode is None:
        baseline_mode = await _session_agent_mode()
    effective_mode = str(baseline_mode)
    mode_switched = False
    mode_refresh = False
    if raw_mode is not None:
        selected_mode = str(raw_mode)
        if selected_mode != baseline_mode:
            if await _persist_agent_mode(selected_mode):
                effective_mode = selected_mode
                mode_switched = True
            else:
                effective_mode = baseline_mode
            mode_refresh = True
        else:
            # Untouched/stale field: keep the authoritative server mode
            # instead of letting an old Confirm overwrite it.
            effective_mode = await _session_agent_mode()
            mode_refresh = effective_mode != baseline_mode
    logger.info(
        "Settings updated: provider=%s model=%s mode=%s working_dir=%s agent_mode=%s",
        settings.provider,
        settings.model,
        settings.permission_mode,
        settings.working_dir,
        effective_mode,
    )
    provider_changed = settings.provider != previous_provider
    if provider_changed or settings.working_dir != payload.working_dir or mode_refresh:
        # Re-send the panel: either the Model combobox must re-list only the
        # new provider's models, the guard kept a project the stale field
        # tried to wipe, or the mode selector must show the applied/reverted
        # mode — the dialog must display the value actually saved.
        if mode_refresh:
            await _resend_settings_panel(settings, agent_mode=effective_mode)
        else:
            await _show_settings_panel(settings, agent_mode=effective_mode)
    if mode_refresh:
        await _show_sidebar()
    # The baselines track what the *client* last showed/submitted, not what
    # the server saved behind its back: a re-render (ChatSettings.send) goes
    # to uncontrolled widgets, so an already-open dialog can still show the
    # previous value. Re-baselining on a rejected edit would let the stale
    # field win on the next Confirm (the open-project race).
    cl.user_session.set("panel_working_dir", payload.working_dir or "")
    cl.user_session.set(
        "panel_agent_mode", effective_mode if mode_switched else baseline_mode
    )
    workspace_note = (
        f"\nProject: `{settings.working_dir}`" if settings.working_dir else ""
    )
    provider_note = ""
    if provider_changed:
        provider_note = (
            f"\nProvider: `{settings.provider or 'Auto'}` — "
            "the model list was refreshed."
        )
    mode_note = f"\nAgent Mode: `{effective_mode}`" if mode_switched else ""
    await cl.Message(
        content=(
            "Settings saved — they apply from the next message."
            f"{provider_note}{workspace_note}{mode_note}"
        )
    ).send()


@cl.on_settings_edit
async def on_settings_edit(settings_data: dict) -> None:
    """Live-refresh the Model combobox when Provider changes (open dialog).

    Chainlit has no dependent selects: the client only emits
    ``chat_settings_edit`` while the panel dialog is open, carrying the
    *whole* form (a TextInput fires it per keystroke). The panel is
    therefore re-sent only when the payload's provider differs from the
    one the currently displayed panel was built with
    (``panel_provider``) — otherwise a keystroke in the Allow List would
    reset the form and drop the focus.

    The re-send is transient: nothing is written to the settings file
    (the user may still press Cancel), and the widgets are built from
    the payload, so unsaved edits to the other fields survive the
    refresh. A model left over from another provider is simply not in
    the new list, so the Model select falls back to the first valid
    choice.
    """
    settings = _settings_from_payload(settings_data, current=load_settings())
    if settings.provider == cl.user_session.get("panel_provider"):
        return  # not a provider change — leave the dialog alone
    logger.info(
        "Settings edit: provider=%s -> refreshing the model list",
        settings.provider or "Auto",
    )
    # The re-render is built from the (possibly edited) payload, but the
    # stale-field baselines must keep tracking the values rendered from the
    # *saved* settings — otherwise a working_dir / Agent Mode edited in this
    # dialog would look "untouched" on Confirm and the guard would drop it.
    transient_mode = settings_data.get("Agent Mode")
    await _resend_settings_panel(
        settings,
        agent_mode=str(transient_mode) if transient_mode is not None else None,
    )


@cl.action_callback("new_session")
async def on_new_session(action: cl.Action) -> None:
    """Start a fresh session through ``POST /sessions``."""
    try:
        async with make_client() as client:
            thread_id, _ = await _create_session(client)
    except (httpx.HTTPError, ApiError) as exc:
        await cl.Message(content=f"Cannot start a new session: {exc}").send()
        return

    cl.user_session.set("thread_id", thread_id)
    _store_pending(None)
    logger.info("New session started: thread_id=%s", thread_id)
    await cl.Message(content=f"New session started: {thread_id[:8]}").send()
    # P-42: re-read the new session's mode from the server and refresh the
    # Select (fresh baseline) and the sidebar's Mode line.
    mode = await _session_agent_mode()
    await _show_settings_panel(load_settings(), agent_mode=mode)
    await _show_sidebar()


@cl.action_callback("switch_session")
async def on_switch_session(action: cl.Action) -> None:
    """Switch to an existing session and replay its history."""
    thread_id = action.payload.get("thread_id")
    if not thread_id:
        await cl.Message(content="Invalid session ID").send()
        return

    try:
        async with make_client() as client:
            found = await _load_history(client, str(thread_id))
    except httpx.HTTPError as exc:
        await cl.Message(content=f"Failed to switch session: {exc}").send()
        return

    if not found:
        await cl.Message(
            content=f"Session {str(thread_id)[:8]} not found on the server."
        ).send()
        return

    cl.user_session.set("thread_id", str(thread_id))
    # Adopt the session's open project as the UI default so a new session
    # seeded from it opens the same folder. A session without a project
    # clears the default — otherwise its stale project would leak into the
    # next turn (turns no longer ship an override, so the session row is the
    # source of truth for the current one).
    row = cl.user_session.get("session_row") or {}
    stored = str(row.get("working_dir") or "")
    settings = load_settings()
    adopted = stored or None
    if settings.working_dir != adopted:
        settings.working_dir = adopted
        save_settings(settings)
    # P-42: always refresh the Select from the switched session's row
    # (GET /sessions/{id} in _load_history) and start a fresh mode baseline;
    # keep the working-dir client baseline so an open dialog stays guarded.
    mode = _mode_from_row(row)
    await _resend_settings_panel(settings, agent_mode=mode)
    cl.user_session.set("panel_agent_mode", mode)
    logger.info("Switched to session: thread_id=%s", thread_id)
    await cl.Message(content=f"Switched to session: {str(thread_id)[:8]}").send()
    await _show_sidebar()


@cl.on_message
async def on_message(message: cl.Message) -> None:
    """Stream one user turn through the FastAPI SSE endpoint (M-15/M-24)."""
    thread_id = cl.user_session.get("thread_id")
    text = (message.content or "").strip()
    if not thread_id:
        await cl.Message(content=_SESSION_HINT).send()
        return
    if not text:
        return
    if text == "/learn" or text.startswith("/learn "):
        # M-26: slash-command — a memory write, never a chat turn.
        await _handle_learn(str(thread_id), text)
        return
    if text == "/open" or text.startswith("/open "):
        # Folder browser — open a project, never a chat turn.
        await _handle_open(text)
        return
    memory_action = _memory_action(text)
    if memory_action is not None:
        # M-27: slash-command — reads/compacts L0, never a chat turn.
        await _handle_memory(str(thread_id), memory_action)
        return
    if text == "/skills" or text.startswith("/skills "):
        # B-07: slash-command — skills management, never a chat turn.
        await _handle_skills(text)
        return

    settings = load_settings()
    overrides = {**settings_payload(settings), **slash_payload(text)}
    status = TurnStatus(mode=_mode_from_row(cl.user_session.get("session_row")))
    await status.send()
    reply = cl.Message(content="")
    steps: dict[str, Any] = {}

    # Recover a permission pause stored from an earlier message/session.
    pending: PendingInterrupt | None = None
    stored = cl.user_session.get("pending_interrupt")
    if isinstance(stored, dict):
        row = await _session_row() or {}
        server_pending = _pending_from(row.get("pending_interrupt"))
        if server_pending is not None:
            pending = server_pending
        else:
            _store_pending(None)

    done: dict[str, Any] = {}
    error = ""
    paused = False

    try:
        async with make_client() as client:
            if pending is None:
                done, pending, error = await _stream(
                    client,
                    f"/sessions/{thread_id}/messages",
                    {**overrides, "content": text},
                    reply,
                    steps,
                    status=status,
                )
                # Show degraded warning if applicable
                if done.get("degraded"):
                    await _send_degraded_warning()
                _store_pending(pending if done.get("status") == "interrupted" else None)
            else:
                # The server already paused at the permission gate: asking the
                # user again must not start a second turn on top of the pause.
                done = {"status": "interrupted"}

            # M-16: resolve permission pauses - ask, resume, re-check.
            # A batch pauses once per tool call, so this is a loop.
            while True:
                if error or done.get("status") == "error":
                    break
                if done.get("status") != "interrupted":
                    break
                if pending is None:
                    await status.update(status="paused")
                    await cl.Message(content=_INTERRUPT_HINT).send()
                    break

                await status.update(status="waiting_permission", tool=pending.tool)
                _store_pending(pending)
                if load_settings().auto_approve:
                    answer = "approve"
                    logger.info(
                        "Permission auto-approved: tool=%s thread_id=%s",
                        pending.tool,
                        thread_id,
                    )
                else:
                    answer = await ask_permission(pending)
                    logger.info(
                        "Permission %s: tool=%s thread_id=%s",
                        answer,
                        pending.tool,
                        thread_id,
                    )
                if answer == TIMEOUT or answer not in _DECISIONS:
                    # A timeout is NOT a deny: leave the graph paused on the
                    # server and remember the pending call so the next message
                    # re-opens the prompt instead of silently refusing work.
                    paused = True
                    _store_pending(pending)
                    await status.update(status="paused", tool=pending.tool)
                    await cl.Message(
                        content=_PERMISSION_PAUSED_HINT.format(tool=pending.tool)
                    ).send()
                    await _show_pending_prompt(pending)
                    break
                done, pending, error = await _stream(
                    client,
                    f"/sessions/{thread_id}/resume",
                    {**overrides, "decision": _DECISIONS[answer]},
                    reply,
                    steps,
                    status=status,
                )
                # Show degraded warning if applicable
                if done.get("degraded"):
                    await _send_degraded_warning()
                _store_pending(pending if done.get("status") == "interrupted" else None)
    except ApiError as exc:
        logger.exception("UI run failed (thread_id=%s)", thread_id)
        await _close_steps(steps)
        await status.update(status="error", error=str(exc))
        await cl.Message(content=f"Run failed: {exc}").send()
        return
    except httpx.HTTPError as exc:
        logger.exception("API request failed (thread_id=%s)", thread_id)
        await _close_steps(steps)
        await status.update(status="error", error=str(exc))
        await cl.Message(
            content=(
                f"FastAPI server unreachable at `{api_url()}` ({exc}) - "
                "start it with `make dev` and retry."
            )
        ).send()
        return

    await _close_steps(
        steps,
        status="paused" if paused or done.get("status") == "interrupted" else "ok",
    )
    if paused:
        if reply.content:
            await reply.send()
        return
    if error or done.get("status") == "error":
        await cl.Message(content=f"Run failed: {error or 'unknown error'}").send()
        return
    if reply.content:
        await reply.send()


async def _handle_skills(text: str) -> None:
    """Handle skills management commands (B-07/B-19), never a chat turn."""
    skills_ui = get_skills_ui()

    if text == "/skills":
        # Show skills browser
        await skills_ui.show_skills_browser()
    elif text.startswith("/skills activate "):
        await skills_ui.activate_skill(text[len("/skills activate ") :].strip())
    elif text.startswith("/skills deactivate "):
        await skills_ui.deactivate_skill(text[len("/skills deactivate ") :].strip())
    elif text.startswith("/skills info "):
        await skills_ui.show_skill_info(text[len("/skills info ") :].strip())
    else:
        await cl.Message(
            content="Usage: /skills [activate|deactivate|info] <skill_name>"
        ).send()
