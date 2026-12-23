"""Tool: todo_write / todo_read — session-scoped planning (P-34).

Contract (analytics/PROMPT_PRODUCTION.md §24.7)::

    todo_write(todo_list) -> str    # replace the current plan
    todo_read() -> str              # read the current plan

Each entry has ``{id, content, status: pending|in_progress|completed,
priority: low|medium|high}``. Plans live in the DFC Persistence layer
(keyed by ``session_id``, mirrored into HOT/Redis, deep-copied in
``dfc.snapshot()``) and are checkpointed in LangGraph state, so they survive
context compaction and are visible in the system prompt of the next turn.

Every successful ``todo_write`` publishes one ``plan`` custom event — the
single event source for Chainlit/Next.js plan panels and ACP
``session/update plan``.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.config import get_settings
from app.core.dfc import ensure_dfc
from app.core.observability.spans import timed_span
from app.core.plan_events import emit_plan_event, normalize_entries
from app.core.security import session_id_from_config

DEFAULT_SESSION_ID = "default"


def _session_id(runtime: ToolRuntime | None) -> str:
    return (
        session_id_from_config(getattr(runtime, "config", None)) or DEFAULT_SESSION_ID
    )


@tool
async def todo_write(
    todo_list: Annotated[
        list[dict[str, Any]],
        "Plan entries: [{id, content, status: pending|in_progress|completed, "
        "priority: low|medium|high}]. Replaces the session's current plan.",
    ],
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode; carries configurable.thread_id.",
    ] = None,
) -> str:
    """Record or update the multi-step plan for this session."""
    session_id = _session_id(runtime)
    attrs: dict[str, Any] = {
        "todo.session_id": session_id,
        "todo.count": 0,
        "todo.status": "ok",
    }
    with timed_span(
        span_type="tool.todo_write", name="tool.todo_write", attributes=attrs
    ) as attrs:
        try:
            entries = normalize_entries(todo_list)
        except ValueError as exc:
            attrs["todo.status"] = "error"
            raise ToolException(str(exc)) from exc
        limit = get_settings().todo_max_items
        if len(entries) > limit:
            attrs["todo.status"] = "error"
            raise ToolException(
                f"todo_list has {len(entries)} items; maximum is {limit}"
            )
        ensure_dfc().set_todos(session_id, entries)
        attrs["todo.count"] = len(entries)
        emit_plan_event(entries, source="todo_write")
        return json.dumps(
            {"session_id": session_id, "count": len(entries), "entries": entries},
            ensure_ascii=False,
        )


@tool
async def todo_read(
    filter_status: Annotated[
        str | None,
        "Optional status filter: pending, in_progress or completed.",
    ] = None,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode; carries configurable.thread_id.",
    ] = None,
) -> str:
    """Return the current plan for this session as one JSON document."""
    session_id = _session_id(runtime)
    entries = ensure_dfc().get_todos(session_id)
    if filter_status:
        entries = [item for item in entries if item.get("status") == filter_status]
    with timed_span(
        span_type="tool.todo_read",
        name="tool.todo_read",
        attributes={"todo.session_id": session_id, "todo.count": len(entries)},
    ):
        return json.dumps(
            {"session_id": session_id, "entries": entries}, ensure_ascii=False
        )
