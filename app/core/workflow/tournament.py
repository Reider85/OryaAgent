"""Tournament executor (P-23): N parallel executors + judge selects a winner.

The planner's ``tier=tournament`` (B-25) activates this module through the
tri-model graph; A-18's ``normalize_tier`` keeps degrading the router's
``tournament`` tier to ``large``, so nothing here changes the ALPHA/v6
router contract. Every executor receives its own ``dfc.snapshot()`` (B-24)
and candidate execution is delegated to the pipeline's injected
``run_candidate`` callback, which preserves tool permissions and injection
spans. A cost estimate exceeding ``tournament_max_cost_usd`` degrades to one
executor **before** any model starts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import get_settings, tournament_block
from app.core.cost_tracker import price_usd
from app.core.llm.factory import get_llm
from app.core.observability.spans import timed_span
from app.core.workflow import tournament_metrics
from app.core.workflow.prompts import EXECUTE_PROMPT
from app.core.workflow.state import Plan

logger = logging.getLogger(__name__)

#: Conservative per-executor estimate: ~4K input + 1K output tokens.
EST_INPUT_TOKENS = 4000
EST_OUTPUT_TOKENS = 1000
JUDGE_EST_INPUT_TOKENS = 2000
JUDGE_EST_OUTPUT_TOKENS = 200

RunCandidate = Callable[[Any, Any], Awaitable[dict[str, Any]]]
RunSingle = Callable[[Any, list[str]], Awaitable[dict[str, Any]]]
JudgeFn = Callable[[Any, list[str], list[Any]], Awaitable[int]]


@dataclass
class ExecutorCandidate:
    """One executor's finished attempt."""

    alias: str
    diff: str
    output: str = ""
    tools_used: list[str] = field(default_factory=list)
    tokens: dict[str, int] = field(default_factory=dict)
    cost_usd: float = 0.0
    error: str = ""


@dataclass
class TournamentResult:
    """Serializable outcome of one tournament turn (P-23)."""

    verdict: str
    winner_idx: int | None = None
    winner: ExecutorCandidate | None = None
    candidates: list[ExecutorCandidate] = field(default_factory=list)
    cost_usd: float = 0.0
    replans: int = 0
    degraded: bool = False
    criteria: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready view of the result."""
        return {
            "verdict": self.verdict,
            "winner_idx": self.winner_idx,
            "winner": self.winner.__dict__ if self.winner else None,
            "candidates": [candidate.__dict__ for candidate in self.candidates],
            "cost_usd": self.cost_usd,
            "replans": self.replans,
            "degraded": self.degraded,
            "criteria": list(self.criteria),
        }


class TournamentExecutor:
    """Run ``n`` executors concurrently and let a judge pick the best diff."""

    def __init__(
        self,
        executors: list[tuple[Any, str, float | None]] | None = None,
        judge: JudgeFn | None = None,
        dfc: Any = None,
        *,
        tools: list[Any] | None = None,
        policy: Any = None,
        identity: str | None = None,
        budget_usd: float | None = None,
        max_replans: int | None = None,
        run_candidate: RunCandidate | None = None,
        run_single: RunSingle | None = None,
        symbolic_fallback: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self.executors = executors
        self.judge = judge
        self.dfc = dfc
        self.tools = list(tools or [])
        self.policy = policy
        self.identity = identity
        self.budget_usd = budget_usd
        self.max_replans = max_replans
        self.run_candidate = run_candidate
        self.run_single = run_single
        self.symbolic_fallback = symbolic_fallback

    @staticmethod
    def _split_csv(value: str) -> list[str]:
        return [part.strip() for part in str(value or "").split(",") if part.strip()]

    def _configured_executors(self) -> list[tuple[Any, str, float | None]]:
        """Build executor models from settings / user YAML (no hardcoded ids)."""
        settings = get_settings()
        yaml_models = tournament_block().get("models")
        if (
            isinstance(yaml_models, list)
            and yaml_models
            and all(isinstance(item, str) and item for item in yaml_models)
        ):
            aliases = list(yaml_models)
        else:
            aliases = self._split_csv(settings.tournament_models)
        if not aliases:
            raise RuntimeError("P-23: no tournament models configured")
        temperatures = self._split_csv(settings.tournament_temperatures)
        out: list[tuple[Any, str, float | None]] = []
        for index in range(max(1, settings.tournament_n)):
            alias = aliases[index % len(aliases)]
            raw_temp = temperatures[index % len(temperatures)] if temperatures else ""
            temperature: float | None = None
            if raw_temp:
                try:
                    temperature = float(raw_temp)
                except ValueError:
                    temperature = None
            try:
                model = get_llm(model=alias, temperature=temperature)
            except Exception:
                # Some aliases are reasoning models without tool calling (A-20).
                model = get_llm(
                    model=alias, require_tools=False, temperature=temperature
                )
            out.append((model, alias, temperature))
        return out

    async def _default_judge(
        self, plan: Any, criteria: list[str], candidates: list[Any]
    ) -> int:
        """Judge through the MCP facade when enabled, otherwise in-process."""
        from app.mcp.judge_mcp import select_winner, select_winner_via_mcp

        settings = get_settings()
        if settings.judge_mcp_enabled:
            try:
                return await select_winner_via_mcp(plan, criteria, candidates)
            except Exception as exc:
                logger.warning(
                    "judge-mcp unavailable (P-23); falling back in-process: %s", exc
                )
        return await select_winner(plan, criteria, candidates)

    def _estimate_cost(self, aliases: list[str], n: int) -> float:
        """Estimated cost of ``n`` executors using their configured aliases."""
        if not aliases:
            return 0.0
        return sum(
            price_usd(
                aliases[index % len(aliases)], EST_INPUT_TOKENS, EST_OUTPUT_TOKENS
            )
            for index in range(max(1, n))
        )

    async def _run_one(
        self,
        model: Any,
        alias: str,
        temperature: float | None,
        plan: Any,
        criteria: list[str],
    ) -> ExecutorCandidate:
        """Execute one candidate against a private DFC snapshot."""
        snapshot = self.dfc.snapshot() if self.dfc is not None else None
        try:
            if self.run_candidate is not None:
                result = await self.run_candidate(model, snapshot)
            else:
                prompt = EXECUTE_PROMPT.format(
                    task=str(getattr(plan, "steps", [""])[0])
                    if getattr(plan, "steps", None)
                    else "",
                    steps="\n".join(
                        f"{index + 1}. {step}"
                        for index, step in enumerate(getattr(plan, "steps", []))
                    ),
                    criteria="\n".join(f"- {item}" for item in criteria),
                    prefetch_hints="\n".join(
                        f"- {hint}" for hint in getattr(plan, "prefetch_hints", [])
                    ),
                    tier="tournament",
                    hot_context="",
                )
                response = await model.ainvoke(
                    [
                        SystemMessage(
                            content="Execute the plan. Use tools when needed."
                        ),
                        HumanMessage(content=prompt),
                    ]
                )
                content = getattr(response, "content", response)
                text = content if isinstance(content, str) else str(content)
                result = {
                    "success": True,
                    "message": text,
                    "output": text,
                    "diff": text,
                    "tools_used": [],
                }
            input_tokens = int(result.get("input_tokens", 0) or 0)
            output_tokens = int(result.get("output_tokens", 0) or 0)
            return ExecutorCandidate(
                alias=alias,
                diff=str(result.get("diff") or result.get("output") or ""),
                output=str(result.get("output") or ""),
                tools_used=[str(name) for name in result.get("tools_used", [])],
                tokens={"input": input_tokens, "output": output_tokens},
                cost_usd=float(
                    result.get("cost_usd")
                    or price_usd(alias, input_tokens, output_tokens)
                ),
            )
        except Exception as exc:
            logger.warning("tournament executor %s failed (P-23): %s", alias, exc)
            return ExecutorCandidate(
                alias=alias, diff="", error=str(exc), output=str(exc)
            )

    def _stricter_plan(self, plan: Any, criteria: list[str]) -> Any:
        """Replan on disagreement with tightened criteria (deterministic)."""
        if not hasattr(plan, "to_dict"):
            return plan
        stricter = [f"{criterion} (strict)" for criterion in criteria] or [
            "Every success criterion must be satisfied"
        ]
        try:
            return Plan(
                steps=list(getattr(plan, "steps", [])),
                criteria=stricter,
                prefetch_hints=list(getattr(plan, "prefetch_hints", [])),
                tier="tournament",
                cacheable_prefix=getattr(plan, "cacheable_prefix", ""),
                session_id=getattr(plan, "session_id", None),
            )
        except Exception:
            return plan

    async def _run_single(
        self, plan: Any, criteria: list[str]
    ) -> tuple[TournamentResult, list[str]]:
        """Cost-driven degrade: one regular executor, no parallel fan-out."""
        settings = get_settings()
        alias = settings.tournament_models.split(",")[0].strip()
        result: dict[str, Any] = {}
        if self.run_single is not None:
            result = await self.run_single(plan, criteria)
        else:
            models = self.executors or self._configured_executors()
            model, alias, _ = models[0]
            result = await self.run_candidate(model, None) if self.run_candidate else {}
        candidate = ExecutorCandidate(
            alias=alias,
            diff=str(result.get("diff") or result.get("output") or ""),
            output=str(result.get("output") or ""),
            tools_used=[str(name) for name in result.get("tools_used", [])],
            cost_usd=float(result.get("cost_usd", 0.0) or 0.0),
        )
        tournament_metrics.count_degrade()
        return (
            TournamentResult(
                verdict="degraded",
                winner_idx=0,
                winner=candidate,
                candidates=[candidate],
                cost_usd=candidate.cost_usd,
                degraded=True,
                criteria=list(criteria),
            ),
            [alias],
        )

    async def run(
        self,
        plan: Any,
        criteria: list[str],
        budget_usd: float = 0.10,
    ) -> TournamentResult:
        """Run the tournament and return the judge's decision.

        ``budget_usd`` keeps the Architect's public signature; when the
        caller leaves the default, the effective Settings value wins.
        """
        settings = get_settings()
        budget = (
            settings.tournament_max_cost_usd
            if budget_usd == 0.10
            else float(budget_usd)
        )
        max_replans = (
            min(2, max(0, settings.tournament_max_replans))
            if self.max_replans is None
            else min(2, max(0, self.max_replans))
        )
        executors = self.executors or self._configured_executors()
        aliases = [alias for _, alias, _ in executors]
        judge = self.judge or self._default_judge
        judge_alias = settings.tournament_judge_model
        judge_cost = price_usd(
            judge_alias, JUDGE_EST_INPUT_TOKENS, JUDGE_EST_OUTPUT_TOKENS
        )

        with timed_span(
            span_type="agent.tournament",
            name="agent.tournament",
            attributes={
                "tournament.n": len(executors),
                "tournament.models": aliases,
                "tournament.budget_usd": budget,
                "judge.model": judge_alias,
                "judge.cost": judge_cost,
                "concurrent": len(executors) > 1,
            },
        ) as span:
            estimated = self._estimate_cost(aliases, len(executors))
            span["tournament.estimated_cost"] = estimated
            if estimated > budget:
                span["tournament.degraded"] = "true"
                result, used = await self._run_single(plan, criteria)
                span["tournament.models"] = used
                tournament_metrics.add_cost(result.cost_usd)
                tournament_metrics.count_verdict(result.verdict)
                span["tournament.verdict"] = result.verdict
                return result

            span["tournament.degraded"] = "false"
            current_plan = plan
            replans = 0
            candidates: list[ExecutorCandidate] = []
            result = TournamentResult(verdict="fail", criteria=list(criteria))
            total_cost = 0.0
            while True:
                attempts = await asyncio.gather(
                    *[
                        self._run_one(model, alias, temperature, current_plan, criteria)
                        for model, alias, temperature in executors
                    ],
                    return_exceptions=True,
                )
                candidates = [
                    attempt
                    for attempt in attempts
                    if isinstance(attempt, ExecutorCandidate) and not attempt.error
                ]
                total_cost += sum(candidate.cost_usd for candidate in candidates)
                if not candidates:
                    result = TournamentResult(
                        verdict="all_failed", candidates=[], criteria=list(criteria)
                    )
                    break
                winner_idx = int(await judge(current_plan, criteria, candidates))
                span["winner_idx"] = winner_idx
                if 0 <= winner_idx < len(candidates):
                    result = TournamentResult(
                        verdict="pass",
                        winner_idx=winner_idx,
                        winner=candidates[winner_idx],
                        candidates=candidates,
                        cost_usd=total_cost + judge_cost,
                        replans=replans,
                        criteria=list(criteria),
                    )
                    break
                if replans >= max_replans:
                    if self.symbolic_fallback is not None:
                        try:
                            await self.symbolic_fallback()
                        except Exception as exc:
                            logger.warning(
                                "tournament symbolic fallback failed: %s", exc
                            )
                    result = TournamentResult(
                        verdict="fail",
                        candidates=candidates,
                        cost_usd=total_cost + judge_cost,
                        replans=replans,
                        criteria=list(criteria),
                    )
                    break
                replans += 1
                tournament_metrics.count_replan()
                current_plan = self._stricter_plan(current_plan, criteria)

            span["tournament.replans"] = replans
            span["tournament.verdict"] = result.verdict
            span["winner_idx"] = (
                result.winner_idx if result.winner_idx is not None else -1
            )
            tournament_metrics.add_cost(result.cost_usd)
            tournament_metrics.count_verdict(result.verdict)
            return result


__all__ = ["ExecutorCandidate", "TournamentExecutor", "TournamentResult"]
