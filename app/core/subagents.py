"""Generic subagent delegation (P-34).

``SubagentRunner`` executes one bounded subtask against an **immutable
``dfc.snapshot()``** and an isolated result slot: no shared mutable DFC state
between parent and child. Hard limits (analytics/PROMPT_PRODUCTION.md §24.7):

* depth <= 2 — a depth-1 subagent that calls ``task`` gets
  ``ToolException("depth limit")`` (no unbounded recursion);
* max 4 concurrent subagents via ``asyncio.Semaphore`` (extra calls wait);
* per-subagent ``max_cost_usd`` (default $0.05) — over-budget degrades to a
  short report with a span attribute, never raises into the agent loop/UI;
* read-only tool subset by default (no ``write``/``edit``/``bash``); extra
  tools can be allowed via ``ORYA_SUBAGENT_ALLOWED_TOOLS`` and still pass
  through the normal permission policy.

Every run emits ``subagent.run`` with ``depth`` / ``cost_usd`` / ``status``
attributes and ``plan`` custom events for UI status streaming.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import ToolException

from app.core.agent_modes import (
    agent_mode_scope,
    current_agent_mode,
    filter_tools_for_mode,
)
from app.core.config import get_settings
from app.core.cost_tracker import get_cost_identity, get_cost_store, price_usd
from app.core.dfc import DFC, dfc_scope, ensure_dfc
from app.core.graph import build_graph
from app.core.observability.spans import timed_span
from app.core.permissions import PermissionPolicy, get_policy
from app.core.plan_events import emit_plan_event

logger = logging.getLogger(__name__)

MAX_SUBAGENT_DEPTH = 2
DEFAULT_MAX_COST_USD = 0.05
DEFAULT_MAX_PARALLEL = 4
MAX_REPORT_CHARS = 4096
#: Must exceed ``agent_finalize_reserve`` (default 4) so the soft-stop guard
#: does not finalize before the child gets a chance to call one tool.
SUBAGENT_RECURSION_LIMIT = 14

#: Read-only by default; ``task`` stays present as the depth-limit guard.
SUBAGENT_DEFAULT_TOOLS = frozenset(
    {
        "read",
        "grep",
        "glob",
        "list",
        "find",
        "web_search",
        "web_fetch",
        "todo_read",
        "todo_write",
        "task",
    }
)

_subagent_depth: ContextVar[int] = ContextVar("orya_subagent_depth", default=0)
_semaphores: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}
_semaphores_lock = asyncio.Lock()


def current_subagent_depth() -> int:
    """Delegation depth of the current task (0 = top-level agent)."""
    return _subagent_depth.get()


@contextmanager
def subagent_depth_scope(depth: int) -> Iterator[None]:
    """Bind ``depth`` for one subagent run (restores on exit)."""
    token = _subagent_depth.set(depth)
    try:
        yield
    finally:
        _subagent_depth.reset(token)


async def get_subagent_semaphore(limit: int | None = None) -> asyncio.Semaphore:
    """Loop-local semaphore bounding parallel subagent executions."""
    cap = limit if limit is not None else get_settings().subagent_max_parallel
    loop = asyncio.get_running_loop()
    async with _semaphores_lock:
        sem = _semaphores.get(loop)
        if sem is None or getattr(sem, "_orya_limit", None) != cap:
            sem = asyncio.Semaphore(cap)
            sem._orya_limit = cap  # type: ignore[attr-defined]
            _semaphores[loop] = sem
        return sem


def reset_subagent_semaphores() -> None:
    """Drop cached semaphores (tests)."""
    _semaphores.clear()


def _snapshot_prompt(snapshot: DFC, session_id: str | None) -> str:
    """Concise, immutable DFC view handed to the subagent."""
    todos = snapshot.get_todos(session_id or "default")
    lines = [
        "You are a bounded subagent. Complete only the assigned subtask and "
        "return a concise report (no full file dumps). You cannot spawn further "
        "subagents; calling `task` will fail with a depth limit.",
        "Immutable DFC snapshot (your writes stay isolated from the parent):",
        f"- todos: {len(todos)} entries",
    ]
    for item in todos[:20]:
        lines.append(
            f"  * [{item.get('status')}/{item.get('priority')}] "
            f"{item.get('id')}: {str(item.get('content'))[:200]}"
        )
    hot_keys = list(snapshot.hot)[:20]
    lines.append(f"- hot keys: {', '.join(hot_keys) if hot_keys else '(none)'}")
    return "\n".join(lines)


def _report_text(messages: Sequence[Any]) -> str:
    """Extract the last plain assistant answer from a subagent run."""
    for msg in reversed(list(messages)):
        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            content = msg.content
            if isinstance(content, str) and content.strip():
                return content.strip()
            if isinstance(content, list):
                parts = [
                    str(block.get("text") or "")
                    for block in content
                    if isinstance(block, dict) and block.get("text")
                ]
                if parts:
                    return "\n".join(parts).strip()
    return "(no report produced)"


def _usage_cost(messages: Sequence[Any], model_name: str) -> float:
    """Sum token usage from a run via the A-14 ``price_usd`` seam."""
    total = 0.0
    for msg in messages:
        usage = getattr(msg, "usage_metadata", None)
        if not isinstance(usage, dict):
            continue
        total += price_usd(
            model_name,
            int(usage.get("input_tokens") or 0),
            int(usage.get("output_tokens") or 0),
        )
    return total


def _emit_status(source: str, status: str, detail: str) -> None:
    """Stream a subagent status as a plan entry (single event source)."""
    emit_plan_event(
        [
            {
                "content": f"Subagent [{status}]: {detail[:200]}",
                "status": "completed" if status == "completed" else "in_progress",
                "priority": "medium",
            }
        ],
        source=source,
    )


class SubagentRunner:
    """Bounded subtask executor over an immutable DFC snapshot."""

    def __init__(
        self,
        *,
        dfc: DFC | None = None,
        depth: int = 1,
        policy: Any = None,
        model: Any = None,
        tools: Sequence[Any] | None = None,
        checkpointer: Any = None,
        max_cost_usd: float | None = None,
        session_id: str | None = None,
        cost_estimator: Callable[[str], float] | None = None,
    ) -> None:
        self.dfc = dfc if dfc is not None else ensure_dfc()
        self.depth = int(depth)
        self.policy = policy
        self.model = model
        self.tools = list(tools) if tools is not None else None
        self.checkpointer = checkpointer
        self.max_cost_usd = float(
            max_cost_usd
            if max_cost_usd is not None
            else get_settings().subagent_max_cost_usd
        )
        self.session_id = session_id
        self.cost_estimator = cost_estimator or self._default_estimate

    @staticmethod
    def _default_estimate(model_name: str) -> float:
        """Conservative pre-flight estimate for one subagent LLM call."""
        return price_usd(model_name, 1500, 400)

    def _selected_tools(self) -> list[Any]:
        """Child tools, always filtered by the active agent mode (P-40).

        ``ORYA_SUBAGENT_ALLOWED_TOOLS`` widens the build-mode subset only;
        read-only modes still forbid ``write``/``edit``/``bash`` and any
        other tool outside ``READ_ONLY_TOOLS``.
        """
        mode = current_agent_mode()
        if self.tools is not None:
            return filter_tools_for_mode(list(self.tools), mode)
        from app.core.tools import get_tools

        allowed = set(SUBAGENT_DEFAULT_TOOLS)
        allowed.update(get_settings().subagent_allowed_tools_list)
        selected = [
            tool for tool in get_tools() if getattr(tool, "name", "") in allowed
        ]
        return filter_tools_for_mode(selected, mode)

    @staticmethod
    def _policy_for_mode(policy: Any, mode: str) -> Any:
        """Ensure the child's policy enforces ``mode`` without mutating the parent."""
        if policy is None:
            return get_policy(agent_mode=mode)
        if isinstance(policy, PermissionPolicy) and policy.agent_mode != mode:
            child_policy = PermissionPolicy(policy.mode, mode, config=policy.config)
            child_policy._session_allowed = set(policy.session_allowed_tools())
            return child_policy
        return policy

    def _selected_model(self) -> Any:
        if self.model is not None:
            return self.model
        from app.core.llm.factory import get_llm

        return get_llm()

    @staticmethod
    def _model_name(model: Any) -> str:
        return str(
            getattr(model, "model_name", None) or getattr(model, "model", "") or ""
        )

    async def _remaining_budget(self) -> float | None:
        """Remaining daily identity budget, or ``None`` when untracked."""
        identity = get_cost_identity()
        if not identity:
            return None
        try:
            store = get_cost_store()
            limit = await store.get_limit(identity)
            if limit <= 0:
                return None
            spend = await store.get_spend(identity)
            return max(0.0, limit - spend)
        except Exception as exc:  # noqa: BLE001 - cost backend never breaks a turn
            logger.warning("subagent budget check degraded: %s", exc)
            return None

    async def run(self, description: str, *, max_cost_usd: float | None = None) -> str:
        """Run one subtask and return a bounded string report."""
        cap = float(max_cost_usd if max_cost_usd is not None else self.max_cost_usd)
        if self.depth >= MAX_SUBAGENT_DEPTH:
            raise ToolException("depth limit: subagents cannot spawn subagents")

        snapshot = self.dfc.snapshot()
        mode = current_agent_mode()
        attrs: dict[str, Any] = {
            "subagent.depth": self.depth,
            "subagent.cost_usd": 0.0,
            "subagent.status": "running",
            "subagent.degraded": "false",
            "cost.over_budget": "false",
            "subagent.report_chars": 0,
            "subagent.agent_mode": mode,
        }
        with timed_span(
            span_type="subagent.run",
            name="subagent.run",
            attributes=attrs,
        ) as attrs:
            settings = get_settings()
            if not settings.subagents_enabled:
                attrs["subagent.status"] = "disabled"
                attrs["subagent.degraded"] = "true"
                return "Subagent delegation disabled (ORYA_SUBAGENTS_ENABLED=false)."

            # Pre-flight budget check BEFORE constructing an LLM client so an
            # exhausted budget degrades without touching any provider seam.
            preflight_name = self._model_name(self.model) or (
                get_settings().llm_model or ""
            )
            estimate = self.cost_estimator(preflight_name)
            remaining = await self._remaining_budget()
            budget = min(cap, remaining) if remaining is not None else cap
            if budget <= 0 or estimate > cap or estimate > budget:
                attrs["subagent.status"] = "budget_degraded"
                attrs["subagent.degraded"] = "true"
                attrs["cost.over_budget"] = "true"
                attrs["subagent.cost_usd"] = round(estimate, 6)
                _emit_status("subagent", "budget_degraded", description)
                return (
                    "Subagent degraded before launch: estimated cost exceeds "
                    f"budget (cap=${cap:.4f}, remaining="
                    f"{'unlimited' if remaining is None else f'${remaining:.4f}'}). "
                    "Please split or solve the subtask directly."
                )

            model = self._selected_model()
            model_name = self._model_name(model) or preflight_name
            sem = await get_subagent_semaphore()
            async with sem:
                tools = self._selected_tools()
                prompt = _snapshot_prompt(snapshot, self.session_id)
                graph = build_graph(
                    tools,
                    model,
                    self.checkpointer,
                    self._policy_for_mode(self.policy, mode),
                    system_prompt_fn=lambda state, bound: [
                        SystemMessage(content=prompt)
                    ],
                    session_id=self.session_id,
                )
                with (
                    agent_mode_scope(mode),
                    subagent_depth_scope(self.depth),
                    dfc_scope(snapshot),
                ):
                    result = await graph.ainvoke(
                        {"messages": [HumanMessage(content=description)]},
                        {
                            "configurable": {
                                "thread_id": f"subagent:{uuid.uuid4().hex}"
                            },
                            "recursion_limit": SUBAGENT_RECURSION_LIMIT,
                        },
                    )

            messages = (result or {}).get("messages") or []
            cost = _usage_cost(messages, model_name)
            report = _report_text(messages)[:MAX_REPORT_CHARS]
            attrs["subagent.cost_usd"] = round(cost, 6)
            attrs["subagent.report_chars"] = len(report)
            if cost > cap or (remaining is not None and cost > remaining):
                attrs["subagent.status"] = "budget_degraded"
                attrs["subagent.degraded"] = "true"
                attrs["cost.over_budget"] = "true"
                _emit_status("subagent", "budget_degraded", description)
                return (
                    "Subagent degraded after run: cost exceeded budget. "
                    f"Partial report: {report[:1000]}"
                )
            attrs["subagent.status"] = "completed"
            _emit_status("subagent", "completed", description)
            return report
