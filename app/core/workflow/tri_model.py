"""Tri-Model Pipeline: compiled LangGraph plan → execute → test (B-25, P-24)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from app.core.config import get_settings
from app.core.cost_tracker import price_usd, record_usage
from app.core.observability.spans import emit_span, timed_span
from app.core.security import detect_injection, wrap_untrusted
from app.core.workflow import symbolic_metrics
from app.core.workflow.metrics import (
    count_concurrent_test,
    count_early_abort,
    count_partial_restart,
    count_replan,
    count_turn,
    count_verdict,
)
from app.core.workflow.partial_diff_parser import (
    PartialDiff,
    parse_partial_diff,
    partial_checkable_criteria,
)
from app.core.workflow.prompts import (
    EXECUTE_PROMPT,
    PLAN_PROMPT,
    REPLAN_PROMPT,
    TESTER_PROMPT,
)
from app.core.workflow.state import Plan, TriModelState, Verdict
from app.core.workflow.symbolic_classifier import (
    SymbolicClassifier,
    get_symbolic_classifier,
    try_symbolic_shortcut,
)

logger = logging.getLogger(__name__)

VALID_TIERS = ("small", "large", "tournament")
#: HOT context is capped at ~16K tokens (4 chars/token, ADR-0003).
MAX_HOT_CHARS = 16 * 1024 * 4

ModelResolver = Callable[[str, str], Awaitable[tuple[Any, str]]]


@dataclass
class _ConcurrentSession:
    """Per-turn, single-owner controller for a P-24 partial-diff tester."""

    state: TriModelState
    enabled: bool = False
    abort_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    snapshot: PartialDiff | None = None
    verdict: Verdict | None = None
    early_abort: bool = False
    malformed: bool = False
    degraded: bool = False
    started: bool = False
    streamed: bool = False
    snapshots: int = 0


def _merge_tool_call_chunk(into: dict[int, dict[str, Any]], chunk: Any) -> None:
    """Accumulate streamed tool-call fragments by index (P-24)."""
    for item in getattr(chunk, "tool_call_chunks", None) or []:
        index = int(getattr(item, "index", 0) or 0)
        entry = into.setdefault(index, {"name": "", "args": "", "id": ""})
        name = getattr(item, "name", None)
        if isinstance(name, str):
            entry["name"] += name
        args = getattr(item, "args", None)
        if isinstance(args, str):
            entry["args"] += args
        call_id = getattr(item, "id", None)
        if isinstance(call_id, str):
            entry["id"] = call_id


def _tool_calls_from_chunks(chunks: dict[int, dict[str, Any]]) -> list[Any]:
    """Turn accumulated streamed fragments into tool calls."""
    calls: list[Any] = []
    for entry in chunks.values():
        try:
            args = json.loads(entry["args"]) if entry["args"] else {}
        except (TypeError, ValueError):
            args = {}
        if not isinstance(args, dict):
            args = {}
        calls.append({"name": entry["name"], "args": args})
    return calls


class BudgetBlockedError(RuntimeError):
    """The identity exhausted its daily budget (429 equivalent)."""


def _response_text(response: Any) -> str:
    """Flatten a chat-model response into plain text."""
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif hasattr(block, "text"):
                parts.append(str(block.text))
        return "\n".join(parts)
    return str(content)


def _parse_json(text: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating ```json fences and leading prose."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```", 2)[1]
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _usage(response: Any) -> tuple[int, int]:
    """Read input/output token counts from a LangChain response."""
    usage = getattr(response, "usage_metadata", None) or {}
    if hasattr(usage, "get"):
        input_tokens = usage.get("input_tokens", 0)
        output_tokens = usage.get("output_tokens", 0)
    else:
        input_tokens = getattr(usage, "input_tokens", 0)
        output_tokens = getattr(usage, "output_tokens", 0)
    try:
        return int(input_tokens or 0), int(output_tokens or 0)
    except (TypeError, ValueError):
        return 0, 0


def _model_name(model: Any, alias: str) -> str:
    """Best-effort pricing key for a resolved model object."""
    for attr in ("llm_model", "model_name", "model", "model_id"):
        value = getattr(model, attr, None)
        if isinstance(value, str) and value:
            return value
    return alias


def _tool_text(result: Any) -> str:
    """Normalize one tool result to text."""
    content = getattr(result, "content", result)
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(content)


class TriModelPipeline:
    """Three-model turn: small planner → large executor → small tester.

    The compiled graph is available via :meth:`build`; :meth:`execute_turn`
    is the convenience wrapper used by the batch runner (P-20). Models may
    be injected directly (tests) or through ``model_resolver``, which maps
    ``(identity, tier)`` to ``(chat_model, alias)`` via the A-18 seam.
    """

    def __init__(
        self,
        planner: Any = None,
        executor: Any = None,
        tester: Any = None,
        dfc: Any = None,
        max_replans: int = 2,
        concurrent_tester: bool = False,
        *,
        planner_model: Any = None,
        executor_model: Any = None,
        tester_model: Any = None,
        tools: list[Any] | None = None,
        policy: Any = None,
        identity: str | None = None,
        model_resolver: ModelResolver | None = None,
        symbolic_classifier: SymbolicClassifier | None = None,
        tournament_executor: Any = None,
        best_of_n_executor: Any = None,
    ) -> None:
        self.planner = planner if planner is not None else planner_model
        self.executor = executor if executor is not None else executor_model
        self.tester = tester if tester is not None else tester_model
        self.dfc = dfc
        self.max_replans = max(0, min(max_replans, 2))
        self.concurrent_tester = concurrent_tester
        self.tools = list(tools or [])
        self.policy = policy
        self.identity = identity
        self.model_resolver = model_resolver
        self.symbolic_classifier = symbolic_classifier
        self.tournament_executor = tournament_executor
        self.best_of_n_executor = best_of_n_executor
        self._graph: Any = None
        self.total_turns = 0
        self.passed_turns = 0
        self.failed_turns = 0
        self.replan_turns = 0

    def build(self) -> Any:
        """Build and cache the compiled LangGraph subgraph (B-25)."""
        if self._graph is not None:
            return self._graph
        builder = StateGraph(TriModelState)
        builder.add_node("plan", self._plan_node)
        builder.add_node("symbolic", self._symbolic_node)
        builder.add_node("tournament", self._tournament_node)
        builder.add_node("execute", self._execute_node)
        builder.add_node("test", self._test_node)
        builder.add_node("replan", self._replan_node)
        builder.add_edge(START, "plan")
        builder.add_conditional_edges(
            "plan",
            self._route_after_plan_tournament,
            {
                "symbolic": "symbolic",
                "tournament": "tournament",
                "execute": "execute",
            },
        )
        builder.add_conditional_edges(
            "symbolic",
            self._route_after_symbolic,
            {"test": "test", "execute": "execute"},
        )
        builder.add_edge("tournament", "test")
        builder.add_edge("execute", "test")
        builder.add_conditional_edges(
            "test",
            self._route_after_test,
            {"replan": "replan", "execute": "execute", "end": END},
        )
        builder.add_edge("replan", "execute")
        self._graph = builder.compile()
        return self._graph

    async def build_graph(self) -> Any:
        """Async compatibility alias for :meth:`build`."""
        return self.build()

    async def _resolve_model(
        self, state: TriModelState, role: str, tier: str
    ) -> tuple[Any, str]:
        """Pick a model through the A-18 seam or use the injected one."""
        identity = self.identity or state.get("identity") or "tri-model"
        if self.model_resolver is not None:
            model, alias = await self.model_resolver(identity, tier)
            if alias:
                state.setdefault("models", {})[role] = alias
            return model, alias or _model_name(model, role)
        model = self._models_for(role)
        alias = _model_name(model, role)
        state.setdefault("models", {})[role] = alias
        return model, alias

    def _models_for(self, role: str) -> Any:
        attr = {
            "plan": "planner",
            "replan": "planner",
            "test": "tester",
        }.get(role, role)
        model = getattr(self, attr, None)
        if model is None:
            raise RuntimeError(f"tri-model: no {role} model configured")
        return model

    async def _invoke(
        self,
        state: TriModelState,
        role: str,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        attributes: dict[str, Any],
    ) -> tuple[str, Any, str]:
        """Call one phase model and accumulate token/cost accounting."""
        model, alias = await self._resolve_model(state, role, tier)
        with timed_span(
            span_type=f"agent.{role if role in ('plan', 'test', 'replan') else 'execute'}",
            name=f"agent.{role}",
            attributes={"concurrent": False, **attributes},
        ) as span:
            response = await model.ainvoke(
                [
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=user_prompt),
                ]
            )
            text = _response_text(response)
            input_tokens, output_tokens = _usage(response)
            span["tokens.input"] = input_tokens
            span["tokens.output"] = output_tokens
            span["model"] = alias
            usd = price_usd(alias, input_tokens, output_tokens)
            span["cost.usd"] = usd
            tokens = state.setdefault("tokens", {})
            phase = tokens.setdefault(role, {"input": 0, "output": 0})
            phase["input"] += input_tokens
            phase["output"] += output_tokens
            state["cost_usd"] = float(state.get("cost_usd", 0.0)) + usd
            return text, response, alias

    def _hot_context(self, plan: Plan, state: TriModelState | None = None) -> str:
        """Build a bounded HOT suffix from the per-task DFC instance."""
        dfc = (state or {}).get("dfc", self.dfc)
        if dfc is None:
            return plan.dynamic_suffix[:MAX_HOT_CHARS]
        hot = str(dfc.assemble_hot(plan.to_dict()) or "")
        return hot[:MAX_HOT_CHARS]

    def _concurrent_enabled(self, state: TriModelState) -> bool:
        """P-24: constructor opt-in or the process-wide kill-switch."""
        settings = get_settings()
        return bool(
            self.concurrent_tester
            or getattr(settings, "concurrent_tester_enabled", False)
        )

    async def _abort_concurrent_test(self, session: _ConcurrentSession) -> None:
        """Cancel a partial tester without blocking the executor."""
        task = session.task
        if task is None or task.done():
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def _stream_response(
        self, bound: Any, messages: list[Any], session: _ConcurrentSession
    ) -> Any:
        """Stream an executor response, publishing immutable partial diffs."""
        stream_events = getattr(bound, "astream_events", None)
        if not session.enabled or not callable(stream_events):
            return await bound.ainvoke(messages)
        session.streamed = True

        text_parts: list[str] = []
        tool_chunks: dict[int, dict[str, Any]] = {}
        direct_calls: list[Any] = []
        final_output: Any = None
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=256)

        async def pump() -> None:
            try:
                async for event in stream_events(messages, version="v2"):
                    await queue.put(("event", event))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("tri-model: executor stream failed: %s", exc)
                await queue.put(("error", exc))
            finally:
                await queue.put(("done", None))

        pump_task = asyncio.create_task(pump())
        get_task = asyncio.create_task(queue.get())
        abort_task = asyncio.create_task(session.abort_event.wait())
        try:
            while True:
                done, _ = await asyncio.wait(
                    {get_task, abort_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if abort_task in done and session.early_abort:
                    break
                if get_task not in done:
                    continue
                kind, payload = get_task.result()
                get_task = asyncio.create_task(queue.get())
                if kind == "done":
                    break
                if kind == "error":
                    logger.warning("tri-model: stream error: %s", payload)
                    break
                event = payload
                name = event.get("event") if isinstance(event, dict) else ""
                if name == "on_chat_model_stream":
                    chunk = event.get("data", {}).get("chunk")
                    if chunk is None:
                        continue
                    text_parts.append(_response_text(chunk))
                    _merge_tool_call_chunk(tool_chunks, chunk)
                    for call in getattr(chunk, "tool_calls", None) or []:
                        if isinstance(call, dict) and call not in direct_calls:
                            direct_calls.append(call)
                    snapshot = parse_partial_diff(
                        "".join(text_parts),
                        max_chars=get_settings().concurrent_tester_max_diff_chars,
                    )
                    session.snapshots += 1
                    if snapshot is not None:
                        await self._observe_partial_diff(session, snapshot)
                elif name == "on_chat_model_end":
                    final_output = event.get("data", {}).get("output")
        finally:
            for task in (get_task, abort_task):
                if not task.done():
                    task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(get_task, abort_task, return_exceptions=True)
            if not pump_task.done():
                pump_task.cancel()
            with suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(
                    pump_task,
                    timeout=get_settings().concurrent_tester_abort_ms / 1000,
                )

        calls = _tool_calls_from_chunks(tool_chunks) + direct_calls
        if final_output is not None:
            if not (getattr(final_output, "tool_calls", None) or []) and calls:
                return SimpleNamespace(
                    content=_response_text(final_output),
                    usage_metadata=getattr(final_output, "usage_metadata", None),
                    tool_calls=calls,
                )
            return final_output
        return SimpleNamespace(
            content="".join(text_parts), usage_metadata={}, tool_calls=calls
        )

    async def _observe_partial_diff(
        self, session: _ConcurrentSession, snapshot: PartialDiff
    ) -> None:
        """Start/abort the partial tester; snapshots are never shared."""
        if session.malformed:
            return
        if snapshot.degraded:
            session.degraded = True
            return
        if snapshot.malformed:
            await self._abort_concurrent_test(session)
            count_partial_restart()
            emit_span(
                span_type="agent.test.concurrent",
                name="agent.test.concurrent",
                attributes={
                    "concurrent": True,
                    "aborted": True,
                    "reason": "malformed_partial_diff",
                    "partial_diff.sha256": snapshot.sha256,
                },
            )
            session.malformed = True
            return
        if session.started or not snapshot.early_checkable:
            return
        plan = session.state["plan"]
        criteria = partial_checkable_criteria(plan.criteria)
        if not criteria:
            return
        session.started = True
        session.snapshot = snapshot
        tester_state: TriModelState = dict(session.state)
        tester_state.update(
            {
                "plan": replace(plan, criteria=criteria),
                "tokens": {},
                "cost_usd": 0.0,
                "diff": snapshot.code,
                "test_log": "",
                "execution_result": {
                    "diff": snapshot.code,
                    "message": snapshot.text,
                    "output": snapshot.text,
                    "test_log": "",
                },
            }
        )
        emit_span(
            span_type="agent.test.concurrent",
            name="agent.test.concurrent",
            attributes={
                "concurrent": True,
                "session_id": session.state.get("session_id", ""),
                "partial_diff.sha256": snapshot.sha256,
                "partial_diff.valid": True,
                "criteria": len(criteria),
            },
        )
        count_concurrent_test()
        session.task = asyncio.create_task(
            self._run_concurrent_test(tester_state, session)
        )

    async def _run_concurrent_test(
        self, tester_state: TriModelState, session: _ConcurrentSession
    ) -> None:
        """Detached tester wrapper: never let a partial verdict break the turn."""
        try:
            await self._test_concurrent_node(tester_state, session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            session.degraded = True
            emit_span(
                span_type="agent.test.concurrent",
                name="agent.test.concurrent",
                status="error",
                attributes={
                    "concurrent": True,
                    "degraded": True,
                    "error": type(exc).__name__,
                },
            )

    async def _test_concurrent_node(
        self, state: TriModelState, session: _ConcurrentSession
    ) -> None:
        """P-24: check only criteria visible in an AST-validated partial diff."""
        snapshot = session.snapshot
        if snapshot is None:
            return
        plan = state["plan"]
        text, _, _ = await self._invoke(
            state,
            "test",
            "small",
            "You check only criteria visible in a partial diff; never execute code.",
            TESTER_PROMPT.format(
                steps="\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan.steps)),
                criteria="\n".join(f"- {c}" for c in plan.criteria),
                diff=snapshot.code[:8000],
                test_log="",
                run_tests=False,
            ),
            {
                "session_id": state.get("session_id", ""),
                "concurrent": True,
                "partial_diff.sha256": snapshot.sha256,
            },
        )
        data = _parse_json(text)
        value = "pass" if str(data.get("verdict", "fail")).lower() == "pass" else "fail"
        confidence = float(data.get("confidence", 1.0) or 1.0)
        is_early_fail = (
            value == "fail"
            and confidence >= get_settings().concurrent_tester_min_confidence
        )
        verdict = Verdict(
            verdict=value,
            message=str(data.get("message", "")),
            confidence=confidence,
            failed_criteria=[str(c) for c in data.get("failed_criteria", [])],
            execution_diff=str(data.get("execution_diff", "")),
            test_duration_ms=0.0,
            is_early_fail=is_early_fail,
        )
        with timed_span(
            span_type="agent.test.concurrent",
            name="agent.test.concurrent",
            attributes={
                "concurrent": True,
                "verdict": value,
                "is_early_fail": is_early_fail,
                "partial_diff.sha256": snapshot.sha256,
            },
        ) as span:
            span["confidence"] = confidence

        main = session.state
        for phase, counts in (state.get("tokens") or {}).items():
            target = main.setdefault("tokens", {}).setdefault(
                phase, {"input": 0, "output": 0}
            )
            target["input"] += int(counts.get("input", 0))
            target["output"] += int(counts.get("output", 0))
        main["cost_usd"] = float(main.get("cost_usd", 0.0)) + float(
            state.get("cost_usd", 0.0)
        )
        session.verdict = verdict
        if is_early_fail:
            session.early_abort = True
            session.abort_event.set()
            count_early_abort()
            emit_span(
                span_type="agent.test.early_abort",
                name="agent.test.early_abort",
                attributes={
                    "concurrent": True,
                    "verdict": "fail",
                    "failed_criteria": len(verdict.failed_criteria),
                    "partial_diff.sha256": snapshot.sha256,
                    "stop_deadline_ms": get_settings().concurrent_tester_abort_ms,
                },
            )

    def _route_after_plan(self, state: TriModelState) -> str:
        """A symbolic match skips the executor path entirely (P-21)."""
        if get_settings().symbolic_shortcut_enabled and state.get("symbolic_tool"):
            return "symbolic"
        return "execute"

    def _route_after_plan_tournament(self, state: TriModelState) -> str:
        """P-23: only the planner's ``tier=tournament`` starts a tournament."""
        if get_settings().symbolic_shortcut_enabled and state.get("symbolic_tool"):
            return "symbolic"
        plan = state.get("plan")
        if (
            plan is not None
            and getattr(plan, "tier", "") == "tournament"
            and get_settings().tournament_enabled
        ):
            return "tournament"
        return self._route_after_plan(state)

    def _tournament_state(
        self,
        base: TriModelState,
        plan: Any,
        criteria: list[str],
        *,
        snapshot: Any = None,
        model: Any = None,
    ) -> TriModelState:
        """Build the isolated state one tournament candidate runs against."""
        return {
            "task": str(base.get("task", "")),
            "session_id": str(base.get("session_id", "")),
            "context": {**(base.get("context") or {}), "criteria": criteria},
            "tools": base.get("tools") or [],
            "identity": str(base.get("identity") or "tri-model"),
            "plan": plan,
            "dfc": snapshot if snapshot is not None else self.dfc,
            "executor_model": model,
            "executor_alias": _model_name(model, "executor")
            if model is not None
            else "",
            "tokens": {},
            "cost_usd": 0.0,
            "models": {},
            "replan_count": 0,
            "attempts": 1,
            "started_at": time.time(),
        }

    async def _tournament_node(self, state: TriModelState) -> dict[str, Any]:
        """P-23: fan out over configured executors and judge their diffs."""
        from app.core.workflow.tournament import TournamentExecutor

        started = time.time()
        plan = state["plan"]
        context = state.get("context") or {}
        supplied = context.get("criteria")
        criteria = (
            [str(item) for item in supplied]
            if isinstance(supplied, list) and supplied
            else [str(item) for item in plan.criteria]
        )
        settings = get_settings()

        async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
            candidate_state = self._tournament_state(
                state, plan, criteria, snapshot=snapshot, model=model
            )
            await self._execute_node(candidate_state)
            usage = (candidate_state.get("tokens") or {}).get("executor") or {}
            return {
                **(candidate_state.get("execution_result") or {}),
                "input_tokens": usage.get("input", 0),
                "output_tokens": usage.get("output", 0),
                "cost_usd": float(candidate_state.get("cost_usd", 0.0) or 0.0),
            }

        async def run_single(plan_arg: Any, criteria_arg: list[str]) -> dict[str, Any]:
            single_state = self._tournament_state(state, plan_arg, criteria_arg)
            await self._execute_node(single_state)
            usage = (single_state.get("tokens") or {}).get("executor") or {}
            return {
                **(single_state.get("execution_result") or {}),
                "input_tokens": usage.get("input", 0),
                "output_tokens": usage.get("output", 0),
                "cost_usd": float(single_state.get("cost_usd", 0.0) or 0.0),
            }

        async def symbolic_fallback() -> bool:
            shortcut = await try_symbolic_shortcut(
                str(state.get("task", "")),
                tools=state.get("tools") or [],
                policy=self.policy,
                classifier=self.symbolic_classifier,
                session_id=str(state.get("session_id", "")),
            )
            if shortcut is None or shortcut.needs_confirm:
                return False
            symbolic_metrics.count_fallback()
            state["tournament_symbolic"] = shortcut  # type: ignore[typeddict-item]
            return True

        budget = float(settings.tournament_max_cost_usd)
        best_of_n_used = settings.best_of_n_enabled and budget < float(
            settings.best_of_n_budget_threshold_usd
        )
        if best_of_n_used:
            from app.core.workflow.best_of_n import BestOfNExecutor

            executor = self.best_of_n_executor or BestOfNExecutor(
                dfc=self.dfc,
                tools=state.get("tools") or [],
                policy=self.policy,
                identity=state.get("identity"),
                run_candidate=run_candidate,
                run_single=run_single,
            )
        else:
            executor = self.tournament_executor or TournamentExecutor(
                dfc=self.dfc,
                tools=state.get("tools") or [],
                policy=self.policy,
                identity=state.get("identity"),
                budget_usd=budget,
                run_candidate=run_candidate,
                run_single=run_single,
                symbolic_fallback=symbolic_fallback,
            )
        try:
            if best_of_n_used:
                result = await executor.run(plan, criteria, n=settings.best_of_n_n)
            else:
                result = await executor.run(plan, criteria, budget_usd=budget)
        except Exception as exc:
            # Fail open: a misconfigured judge/model must not take down the turn.
            logger.warning(
                "tournament/best-of-n unavailable (P-23/P-26); regular executor: %s",
                exc,
            )
            return await self._execute_node(state)
        winner = result.winner
        shortcut = state.get("tournament_symbolic")
        if winner is None and shortcut is not None:
            diff = f"### {shortcut.tool}\n{shortcut.output}"
            winner_text = shortcut.output
        else:
            diff = winner.diff if winner else ""
            winner_text = winner.output if winner else ""
        execution_result = {
            "success": result.verdict in ("pass", "degraded") or winner is not None,
            "message": winner_text,
            "tools_used": list(winner.tools_used) if winner else [],
            "output": winner_text,
            "diff": diff,
            "test_log": (
                f"{'best-of-n' if best_of_n_used else 'tournament'} "
                f"verdict={result.verdict}, replans={result.replans}"
            ),
            "tournament": result.to_dict(),
        }
        tokens = {
            role: dict(values) for role, values in (state.get("tokens") or {}).items()
        }
        phase = tokens.setdefault("executor", {"input": 0, "output": 0})
        for candidate in result.candidates:
            phase["input"] += int(candidate.tokens.get("input", 0))
            phase["output"] += int(candidate.tokens.get("output", 0))
        models = dict(state.get("models") or {})
        if winner:
            models["executor"] = winner.alias
        passed = result.verdict in ("pass", "degraded") or winner is not None
        return {
            "execution_result": execution_result,
            "diff": diff,
            "test_log": str(execution_result["test_log"]),
            "verdict": Verdict(
                verdict="pass" if passed else "fail",
                message=str(execution_result["test_log"]),
                confidence=1.0,
                failed_criteria=[] if passed else list(criteria),
                execution_diff=diff,
            ),
            "tokens": tokens,
            "models": models,
            "cost_usd": float(state.get("cost_usd", 0.0)) + result.cost_usd,
            "tournament_used": True,
            "tournament_result": result.to_dict(),
            "best_of_n_used": best_of_n_used,
            "best_of_n_result": result.to_dict() if best_of_n_used else None,
            "execution_duration_ms": (time.time() - started) * 1000,
        }

    def _route_after_symbolic(self, state: TriModelState) -> str:
        """A usable shortcut goes straight to the tester; otherwise execute."""
        if state.get("symbolic_used") and not state.get("symbolic_fallback"):
            return "test"
        return "execute"

    async def _symbolic_node(self, state: TriModelState) -> dict[str, Any]:
        """Run the classified LSP tool directly, bypassing the executor LLM."""
        started = time.time()
        result = await try_symbolic_shortcut(
            str(state.get("task", "")),
            tools=state.get("tools") or [],
            policy=self.policy,
            classifier=self.symbolic_classifier,
            session_id=str(state.get("session_id", "")),
            classification=(state.get("symbolic_tool"), state.get("symbolic_args")),
        )
        base = {
            "executor_fallback_done": False,
            "symbolic_duration_ms": (time.time() - started) * 1000,
        }
        if result is None:
            return {
                **base,
                "symbolic_used": False,
                "symbolic_fallback": True,
                "test_log": "symbolic shortcut unavailable; executor fallback",
            }
        if result.needs_confirm:
            symbolic_metrics.count_fallback()
            return {
                **base,
                "symbolic_used": False,
                "symbolic_fallback": True,
                "symbolic_confirm": True,
                "test_log": "symbolic rename requires human confirmation",
            }
        diff = f"### {result.tool}\n{result.output}"
        return {
            **base,
            "symbolic_used": True,
            "symbolic_fallback": False,
            "execution_result": {
                "success": True,
                "message": result.output,
                "tools_used": [result.tool],
                "output": result.output,
                "diff": diff,
                "test_log": "",
            },
            "diff": diff,
            "test_log": "",
            "execution_duration_ms": (time.time() - started) * 1000,
        }

    async def _plan_node(self, state: TriModelState) -> dict[str, Any]:
        """Planner phase: parse steps/criteria/prefetch hints/tier."""
        started = time.time()
        task = str(state.get("task", ""))
        symbolic_metrics.count_turn()
        symbolic_tool: str | None = None
        symbolic_args: dict[str, Any] | None = None
        if get_settings().symbolic_shortcut_enabled:
            classifier = self.symbolic_classifier or get_symbolic_classifier()
            symbolic_tool, symbolic_args = await classifier.classify_async(task)
        if symbolic_tool is not None:
            context = state.get("context") or {}
            supplied_criteria = context.get("criteria")
            criteria = (
                [str(c) for c in supplied_criteria]
                if isinstance(supplied_criteria, list) and supplied_criteria
                else ["Task completed successfully"]
            )
            plan = Plan(
                steps=[task],
                criteria=criteria,
                prefetch_hints=[],
                tier="small",
                cacheable_prefix=str(context.get("expected") or ""),
                session_id=str(state.get("session_id", "")) or None,
            )
            return {
                "plan": plan,
                "symbolic_tool": symbolic_tool,
                "symbolic_args": symbolic_args,
                "symbolic_used": False,
                "symbolic_fallback": False,
                "executor_fallback_done": False,
                "plan_duration_ms": (time.time() - started) * 1000,
            }
        tools = state.get("tools") or []
        text, _, _ = await self._invoke(
            state,
            "plan",
            "small",
            "You structure tasks; you never write code.",
            PLAN_PROMPT.format(
                task=task,
                session_id=state.get("session_id", ""),
                context=str(state.get("context", "")),
                tools=", ".join(str(getattr(t, "name", t)) for t in tools),
                max_steps=5,
            ),
            {"session_id": state.get("session_id", ""), "task": task[:500]},
        )
        data = _parse_json(text)
        steps = [str(s) for s in data.get("steps", []) if str(s).strip()]
        criteria = [str(c) for c in data.get("criteria", []) if str(c).strip()]
        hints = [str(h) for h in data.get("prefetch_hints", []) if str(h).strip()]
        tier = str(data.get("tier", "small"))
        if tier not in VALID_TIERS:
            tier = "small"
        if not steps:
            steps = [task] if task else ["Execute the task"]
        context = state.get("context") or {}
        supplied_criteria = context.get("criteria")
        if isinstance(supplied_criteria, list) and supplied_criteria:
            criteria = [str(c) for c in supplied_criteria]
        elif not criteria:
            criteria = ["Task completed successfully"]
        plan = Plan(
            steps=steps,
            criteria=criteria,
            prefetch_hints=hints,
            tier=tier,
            cacheable_prefix=str(context.get("expected") or ""),
            session_id=str(state.get("session_id", "")) or None,
        )
        return {
            "plan": plan,
            "symbolic_tool": None,
            "symbolic_args": None,
            "symbolic_used": False,
            "symbolic_fallback": False,
            "executor_fallback_done": False,
            "plan_duration_ms": (time.time() - started) * 1000,
        }

    async def _execute_tool_calls(
        self, response: Any, tools: list[Any], state: TriModelState
    ) -> tuple[list[str], str, str]:
        """Run permitted tool calls; return (names, rendered diff, log)."""
        used: list[str] = []
        chunks: list[str] = []
        log: list[str] = []
        by_name = {getattr(t, "name", None): t for t in tools}
        for call in getattr(response, "tool_calls", None) or []:
            if isinstance(call, dict):
                name, args = call.get("name"), call.get("args") or {}
            else:
                name, args = (
                    getattr(call, "name", None),
                    getattr(call, "args", {}) or {},
                )
            if not name:
                continue
            if self.policy is not None:
                try:
                    decision = self.policy.check({"name": name, "args": args})
                except Exception as exc:  # fail-closed
                    decision = "deny"
                    log.append(f"{name}: permission check failed: {exc}")
                action = getattr(decision, "action", decision)
                if action != "allow":
                    log.append(f"{name}: skipped ({action})")
                    continue
            tool = by_name.get(name)
            if tool is None:
                log.append(f"{name}: tool not found")
                continue
            used.append(str(name))
            with timed_span(
                span_type="tool.call",
                name=f"tool.call:{name}",
                attributes={"tool.name": str(name)},
            ) as span:
                try:
                    text = _tool_text(await tool.ainvoke(args))
                except Exception as exc:
                    text = f"error: {exc}"
                    span["status"] = "error"
                pattern = detect_injection(text)
                if pattern:
                    span["security.incident"] = "true"
                    text = f"[injection:{pattern}]\n{text}"
            chunks.append(f"### {name}\n{wrap_untrusted(text)}")
        return used, "\n".join(chunks), "\n".join(log)

    async def _execute_node(self, state: TriModelState) -> dict[str, Any]:
        """Executor phase: HOT context + real tool calls + diff."""
        started = time.time()
        plan = state["plan"]
        tools = state.get("tools") or []
        tier = "large" if plan.tier == "tournament" else plan.tier
        prompt = EXECUTE_PROMPT.format(
            task=state.get("task", ""),
            steps="\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan.steps)),
            criteria="\n".join(f"- {c}" for c in plan.criteria),
            prefetch_hints="\n".join(f"- {h}" for h in plan.prefetch_hints),
            tier=tier,
            hot_context=self._hot_context(plan, state),
        )
        injected = state.get("executor_model")
        if injected is not None:
            model = injected
            alias = str(state.get("executor_alias") or _model_name(model, "executor"))
            state.setdefault("models", {})["executor"] = alias
        else:
            model, _ = await self._resolve_model(state, "executor", tier)
        session = _ConcurrentSession(
            state=state, enabled=self._concurrent_enabled(state)
        )
        with timed_span(
            span_type="agent.execute",
            name="agent.execute",
            attributes={
                "concurrent": session.enabled,
                "session_id": state.get("session_id", ""),
                "agent.execute.tier": tier,
                "plan.steps": len(plan.steps),
            },
        ) as span:
            bound = model
            if tools:
                bind_tools = getattr(model, "bind_tools", None)
                if callable(bind_tools):
                    try:
                        bound = bind_tools(tools)
                    except (NotImplementedError, TypeError):  # fake/incompatible
                        bound = model
            response = await self._stream_response(
                bound,
                [
                    SystemMessage(content="Execute the plan. Use tools when needed."),
                    HumanMessage(content=prompt),
                ],
                session,
            )
            if session.streamed and get_settings().llm_trace_enabled:
                alias = state.get("models", {}).get("executor", "")
                input_tokens, output_tokens = _usage(response)
                emit_span(
                    span_type="llm.call",
                    name="llm.call",
                    attributes={
                        "concurrent": True,
                        "model": alias,
                        "tokens.input": input_tokens,
                        "tokens.output": output_tokens,
                        "cost.usd": price_usd(alias, input_tokens, output_tokens),
                        "llm.call.streamed": True,
                    },
                )
                await record_usage("", alias, input_tokens, output_tokens)
            if session.enabled:
                span["partial_diff.snapshots"] = session.snapshots
                span["partial_diff.degraded"] = session.degraded
                span["early_abort"] = session.early_abort
            if session.task is not None and not session.task.done():
                await self._abort_concurrent_test(session)
            text = _response_text(response)
            input_tokens, output_tokens = _usage(response)
            span["tokens.input"] = input_tokens
            span["tokens.output"] = output_tokens
            usd = price_usd(
                state.get("models", {}).get("executor", ""), input_tokens, output_tokens
            )
            span["cost.usd"] = usd
            tokens = state.setdefault("tokens", {})
            phase = tokens.setdefault("executor", {"input": 0, "output": 0})
            phase["input"] += input_tokens
            phase["output"] += output_tokens
            state["cost_usd"] = float(state.get("cost_usd", 0.0)) + usd
            used, tool_diff, tool_log = await self._execute_tool_calls(
                response, tools, state
            )
            diff = "\n".join(part for part in (text, tool_diff) if part)
            span["tool.count"] = len(used)
            span["diff.chars"] = len(diff)
        execution_result = {
            "success": True,
            "message": text,
            "tools_used": used,
            "output": text,
            "diff": diff,
            "test_log": tool_log,
        }
        return {
            "execution_result": execution_result,
            "diff": diff,
            "test_log": tool_log,
            "symbolic_fallback": False,
            "executor_fallback_done": bool(state.get("symbolic_fallback"))
            or bool(state.get("executor_fallback_done")),
            "execution_duration_ms": (time.time() - started) * 1000,
            "partial_diff": session.snapshot,
            "partial_verdict": session.verdict if session.early_abort else None,
            "early_abort_executor": bool(session.early_abort and session.verdict),
            "test_restarted": bool(session.malformed),
        }

    async def _test_node(self, state: TriModelState) -> dict[str, Any]:
        """Tester phase: narrow criteria-only verdict (P-24 early reuse)."""
        started = time.time()
        partial = state.get("partial_verdict")
        if state.get("early_abort_executor") and partial is not None:
            with timed_span(
                span_type="agent.test",
                name="agent.test",
                attributes={
                    "concurrent": True,
                    "early_abort": True,
                    "verdict": partial.verdict,
                    "failed_criteria": len(partial.failed_criteria),
                },
            ) as span:
                span["confidence"] = partial.confidence
            return {
                "verdict": partial,
                "test_duration_ms": partial.test_duration_ms,
                "symbolic_fallback": False,
            }
        plan = state["plan"]
        execution = state.get("execution_result") or {}
        text, _, _ = await self._invoke(
            state,
            "test",
            "small",
            "You check success criteria only; never execute code.",
            TESTER_PROMPT.format(
                steps="\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan.steps)),
                criteria="\n".join(f"- {c}" for c in plan.criteria),
                diff=str(execution.get("diff", ""))[:8000],
                test_log=str(execution.get("test_log", ""))[:4000],
                run_tests=False,
            ),
            {"session_id": state.get("session_id", ""), "concurrent": False},
        )
        data = _parse_json(text)
        raw = str(data.get("verdict", "fail")).lower()
        verdict_value = "pass" if raw == "pass" else "fail"
        verdict = Verdict(
            verdict=verdict_value,
            message=str(data.get("message", "")),
            confidence=float(data.get("confidence", 1.0) or 1.0),
            failed_criteria=[str(c) for c in data.get("failed_criteria", [])],
            execution_diff=str(data.get("execution_diff", "")),
        )
        with timed_span(
            span_type="agent.test",
            name="agent.test",
            attributes={
                "concurrent": False,
                "verdict": verdict_value,
                "failed_criteria": len(verdict.failed_criteria),
            },
        ) as span:
            span["confidence"] = verdict.confidence
        return {
            "verdict": verdict,
            "test_duration_ms": (time.time() - started) * 1000,
            "symbolic_fallback": bool(
                state.get("symbolic_used")
                and verdict_value == "fail"
                and not state.get("executor_fallback_done")
            ),
        }

    def _route_after_test(self, state: TriModelState) -> str:
        """pass → END; symbolic fail → one executor retry; else replan/END."""
        verdict = state.get("verdict")
        value = verdict.verdict if verdict else "fail"
        if state.get("tournament_used"):
            # The tournament owns its bounded 2 replans; do not add more.
            count_verdict(value)
            return "end"
        if state.get("symbolic_fallback") and not state.get("executor_fallback_done"):
            symbolic_metrics.count_fallback()
            return "execute"
        if value == "fail" and int(state.get("replan_count", 0)) < self.max_replans:
            count_verdict("replan")
            return "replan"
        count_verdict(value)
        return "end"

    async def _replan_node(self, state: TriModelState) -> dict[str, Any]:
        """Bounded replan: ask the small planner for an improved plan."""
        replan_count = int(state.get("replan_count", 0)) + 1
        count_replan()
        plan = state["plan"]
        verdict = state.get("verdict")
        text, _, _ = await self._invoke(
            state,
            "replan",
            "small",
            "You improve a failed plan; you never write code.",
            REPLAN_PROMPT.format(
                task=state.get("task", ""),
                steps="\n".join(plan.steps),
                criteria="\n".join(plan.criteria),
                message=verdict.message if verdict else "",
                failed_criteria=", ".join(verdict.failed_criteria) if verdict else "",
                output=str((state.get("execution_result") or {}).get("output", ""))[
                    :6000
                ],
            ),
            {"replan_count": replan_count, "concurrent": False},
        )
        data = _parse_json(text)
        tier = str(data.get("tier", plan.tier))
        if tier not in VALID_TIERS:
            tier = plan.tier
        improved = Plan(
            steps=[str(s) for s in data.get("steps", []) if str(s).strip()]
            or plan.steps,
            criteria=[str(c) for c in data.get("criteria", []) if str(c).strip()]
            or plan.criteria,
            prefetch_hints=[
                str(h) for h in data.get("prefetch_hints", []) if str(h).strip()
            ],
            tier=tier,
            session_id=plan.session_id,
        )
        return {"plan": improved, "replan_count": replan_count, "verdict": None}

    async def execute_turn(
        self,
        session_state: dict[str, Any] | None = None,
        tools: list[Any] | None = None,
        task: str | None = None,
        context: dict[str, Any] | None = None,
        *,
        identity: str | None = None,
    ) -> TurnResult:
        """Run one task through the compiled graph and return a flat result."""
        session_state = session_state or {}
        if task is None and isinstance(session_state.get("task"), str):
            task = session_state["task"]
        task = task or ""
        state: TriModelState = {
            "task": task,
            "session_id": str(session_state.get("session_id", "")),
            "context": context or {},
            "tools": tools if tools is not None else self.tools,
            "identity": identity or self.identity or "tri-model",
            "tokens": {},
            "cost_usd": 0.0,
            "models": {},
            "replan_count": 0,
            "attempts": 1,
            "started_at": time.time(),
        }
        started = time.time()
        final = await self.build().ainvoke(state)
        return self._to_result(final, started)

    async def astream_turn(
        self, state: TriModelState, *, version: str = "v2"
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield compiled-graph v2 events, including executor token streams.

        The executor emits its own `astream_events(..., version="v2")` stream
        inside the graph; forwarding those events here lets callers observe
        partial output without a second model invocation (P-24).
        """
        started = time.time()
        final: TriModelState | None = None
        async for event in self.build().astream_events(state, version=version):
            if isinstance(event, dict) and event.get("event") == "on_chain_end":
                output = event.get("data", {}).get("output")
                if isinstance(output, dict) and "plan" in output:
                    final = output
            yield event
        if final is not None:
            yield {
                "event": "on_turn_end",
                "data": {"output": self._to_result(final, started)},
            }

    def _to_result(self, state: TriModelState, started: float) -> TurnResult:
        """Map final graph state to the serializable turn result."""
        replans = int(state.get("replan_count", 0))
        verdict = state.get("verdict") or Verdict(verdict="fail", message="no verdict")
        result = TurnResult(
            plan=state["plan"],
            execution_result=state.get("execution_result") or {},
            verdict=verdict,
            replan_count=replans,
            attempts=replans + 1,
            total_duration_ms=(time.time() - started) * 1000,
            plan_duration_ms=float(state.get("plan_duration_ms", 0.0)),
            execution_duration_ms=float(state.get("execution_duration_ms", 0.0)),
            test_duration_ms=float(state.get("test_duration_ms", 0.0)),
            tokens=dict(state.get("tokens") or {}),
            cost_usd=float(state.get("cost_usd", 0.0)),
            diff=str(state.get("diff", "")),
            test_log=str(state.get("test_log", "")),
            models=dict(state.get("models") or {}),
            symbolic_used=bool(state.get("symbolic_used", False)),
            tournament_result=state.get("tournament_result"),
            best_of_n_result=state.get("best_of_n_result"),
        )
        self.total_turns += 1
        if verdict.verdict == "pass":
            self.passed_turns += 1
        else:
            self.failed_turns += 1
        if replans:
            self.replan_turns += 1
        count_turn()
        return result

    def get_statistics(self) -> dict[str, Any]:
        """Serializable pipeline statistics."""
        total = self.total_turns
        return {
            "total_turns": total,
            "passed_turns": self.passed_turns,
            "failed_turns": self.failed_turns,
            "replan_turns": self.replan_turns,
            "pass_rate": (self.passed_turns / total) if total else 0.0,
            "replan_rate": (self.replan_turns / total) if total else 0.0,
            "concurrent_tester": self.concurrent_tester,
            "max_replans": self.max_replans,
        }


class TurnResult:
    """Flat, serializable result of one tri-model turn (B-25/P-20)."""

    def __init__(
        self,
        *,
        plan: Plan,
        execution_result: dict[str, Any],
        verdict: Verdict,
        replan_count: int = 0,
        attempts: int = 1,
        total_duration_ms: float = 0.0,
        plan_duration_ms: float = 0.0,
        execution_duration_ms: float = 0.0,
        test_duration_ms: float = 0.0,
        tokens: dict[str, dict[str, int]] | None = None,
        cost_usd: float = 0.0,
        diff: str = "",
        test_log: str = "",
        models: dict[str, str] | None = None,
        symbolic_used: bool = False,
        tournament_result: dict[str, Any] | None = None,
        best_of_n_result: dict[str, Any] | None = None,
    ) -> None:
        self.plan = plan
        self.execution_result = execution_result
        self.verdict = verdict
        self.replan_count = replan_count
        self.attempts = attempts
        self.total_duration_ms = total_duration_ms
        self.plan_duration_ms = plan_duration_ms
        self.execution_duration_ms = execution_duration_ms
        self.test_duration_ms = test_duration_ms
        self.tokens = tokens or {}
        self.cost_usd = cost_usd
        self.diff = diff
        self.test_log = test_log
        self.models = models or {}
        self.symbolic_used = symbolic_used
        self.tournament_result = tournament_result
        self.best_of_n_result = best_of_n_result

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready view of the turn."""
        return {
            "plan": self.plan.to_dict(),
            "execution_result": self.execution_result,
            "verdict": self.verdict.to_dict(),
            "replan_count": self.replan_count,
            "attempts": self.attempts,
            "total_duration_ms": self.total_duration_ms,
            "plan_duration_ms": self.plan_duration_ms,
            "execution_duration_ms": self.execution_duration_ms,
            "test_duration_ms": self.test_duration_ms,
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "diff": self.diff,
            "test_log": self.test_log,
            "models": self.models,
            "symbolic_used": self.symbolic_used,
            "tournament_result": self.tournament_result,
            "best_of_n_result": self.best_of_n_result,
        }


class MockTriModelGraph:
    """Compatibility shell around the compiled graph (legacy callers)."""

    def __init__(self, pipeline: TriModelPipeline):
        self.pipeline = pipeline

    async def astream_events(self, *args: Any, **kwargs: Any):
        """Stream a minimal event sequence around one turn."""
        yield {"type": "start", "data": {}}
        result = await self.pipeline.execute_turn(*args, **kwargs)
        yield {"type": "end", "data": result.to_dict()}

    async def ainvoke(self, *args: Any, **kwargs: Any) -> TurnResult:
        """Delegate to the pipeline's convenience wrapper."""
        return await self.pipeline.execute_turn(*args, **kwargs)


async def resolve_batch_model(identity: str, tier: str) -> tuple[Any, str]:
    """Default resolver: tier-aware model via the A-13/A-18 seam."""
    from app.core.llm.cost_router import resolve_turn_model
    from app.core.llm.factory import get_llm

    selection = await resolve_turn_model(identity, tier=tier)
    if selection.blocked:
        raise BudgetBlockedError(f"budget exhausted for {identity}")
    alias = selection.model or ""
    return get_llm(model=alias), alias


__all__ = [
    "BudgetBlockedError",
    "MAX_HOT_CHARS",
    "MockTriModelGraph",
    "Plan",
    "TriModelPipeline",
    "TurnResult",
    "Verdict",
    "resolve_batch_model",
]
