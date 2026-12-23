"""Tool: task — delegate a bounded subtask to a generic subagent (P-34).

Contract (analytics/PROMPT_PRODUCTION.md §24.7)::

    task(description, max_cost_usd=None) -> str

The child runs against an immutable ``dfc.snapshot()`` with a read-only tool
subset, depth <= 2, at most 4 parallel subagents and a per-subagent USD cap
(graceful degrade instead of an exception). Depth-2 delegation raises
``ToolException("depth limit")``.
"""

from __future__ import annotations

from typing import Annotated, Any

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.config import get_settings
from app.core.dfc import ensure_dfc
from app.core.observability.spans import timed_span
from app.core.security import session_id_from_config
from app.core.subagents import (
    MAX_SUBAGENT_DEPTH,
    SubagentRunner,
    current_subagent_depth,
)


@tool
async def task(
    description: Annotated[str, "Self-contained subtask for a read-only subagent."],
    max_cost_usd: Annotated[
        float | None,
        "Optional USD cap for this subtask (default: ORYA_SUBAGENT_MAX_COST_USD).",
    ] = None,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode; carries configurable.thread_id.",
    ] = None,
) -> str:
    """Delegate one subtask to a subagent and return its concise report."""
    depth = current_subagent_depth() + 1
    session_id = session_id_from_config(getattr(runtime, "config", None))
    attrs: dict[str, Any] = {
        "task.session_id": session_id or "",
        "task.depth": depth,
        "task.status": "ok",
    }
    with timed_span(span_type="tool.task", name="tool.task", attributes=attrs) as attrs:
        if not description.strip():
            raise ToolException("description cannot be empty")
        if depth >= MAX_SUBAGENT_DEPTH:
            attrs["task.status"] = "depth_limit"
            raise ToolException("depth limit: subagents cannot spawn subagents")
        if not get_settings().subagents_enabled:
            attrs["task.status"] = "disabled"
            return "Subagent delegation disabled (ORYA_SUBAGENTS_ENABLED=false)."
        runner = SubagentRunner(
            dfc=ensure_dfc(),
            depth=depth,
            max_cost_usd=max_cost_usd,
            session_id=session_id,
        )
        report = await runner.run(description, max_cost_usd=max_cost_usd)
        attrs["task.report_chars"] = len(report)
        return report
