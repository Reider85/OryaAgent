"""Best-of-N executor (P-26): cheap simplified tournament without a judge.

With ``tier=tournament`` and a per-turn budget below the P-26 threshold, the
tri-model graph runs N executors of the *same* alias at different temperatures
and picks the winner with a deterministic criteria-match score — no judge
model, no shared mutable state. Every executor receives its own
``dfc.snapshot()`` through the injected ``run_candidate`` callback (B-24), and
failed candidates stay in the result instead of escaping as exceptions.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import get_settings
from app.core.cost_tracker import price_usd
from app.core.llm.factory import get_llm
from app.core.llm.registry import resolve_model
from app.core.observability.spans import timed_span
from app.core.workflow import best_of_n_metrics
from app.core.workflow.prompts import EXECUTE_PROMPT
from app.core.workflow.tournament import ExecutorCandidate

logger = logging.getLogger(__name__)

#: Conservative pre-launch estimate for a cheap two-executor turn.
EST_INPUT_TOKENS = 2500
EST_OUTPUT_TOKENS = 600

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "every",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "must",
        "no",
        "not",
        "of",
        "on",
        "or",
        "should",
        "that",
        "the",
        "there",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9_]+")

RunCandidate = Callable[[Any, Any], Awaitable[dict[str, Any]]]
RunSingle = Callable[[Any, list[str]], Awaitable[dict[str, Any]]]


def _tokens(text: str) -> set[str]:
    """Lowercase alphanumeric tokens with uninteresting words removed."""
    return {
        token
        for token in _TOKEN_RE.findall(str(text or "").lower())
        if token not in _STOPWORDS
    }


def match_score(diff: str, criteria: list[str]) -> float:
    """Deterministic share of criteria tokens present in ``diff`` (0..1).

    The same ``(diff, criteria)`` pair always yields the same float; no model,
    clock or randomness is involved. Empty criteria score zero so a broken
    executor never wins by default.
    """
    haystack = _tokens(diff)
    items = [str(item) for item in (criteria or []) if str(item).strip()]
    if not items:
        return 0.0
    scores: list[float] = []
    for criterion in items:
        needle = _tokens(criterion)
        scores.append((len(haystack & needle) / len(needle)) if needle else 0.0)
    return round(sum(scores) / len(scores), 6)


@dataclass
class BestOfNResult:
    """Serializable outcome of one Best-of-N turn (P-26)."""

    verdict: str
    winner_idx: int | None = None
    winner: ExecutorCandidate | None = None
    candidates: list[ExecutorCandidate] = field(default_factory=list)
    cost_usd: float = 0.0
    replans: int = 0
    degraded: bool = False
    criteria: list[str] = field(default_factory=list)
    tie_break: bool = False
    scores: list[float] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready view of the result (TournamentResult-compatible)."""
        return {
            "verdict": self.verdict,
            "winner_idx": self.winner_idx,
            "winner": self.winner.__dict__ if self.winner else None,
            "candidates": [candidate.__dict__ for candidate in self.candidates],
            "cost_usd": self.cost_usd,
            "replans": self.replans,
            "degraded": self.degraded,
            "criteria": list(self.criteria),
            "tie_break": self.tie_break,
            "scores": list(self.scores),
        }


class BestOfNExecutor:
    """Run N same-model executors concurrently and score their diffs."""

    def __init__(
        self,
        executors: list[tuple[Any, str, float | None]] | None = None,
        dfc: Any = None,
        *,
        tools: list[Any] | None = None,
        policy: Any = None,
        identity: str | None = None,
        budget_usd: float | None = None,
        run_candidate: RunCandidate | None = None,
        run_single: RunSingle | None = None,
    ) -> None:
        self.executors = executors
        self.dfc = dfc
        self.tools = list(tools or [])
        self.policy = policy
        self.identity = identity
        self.budget_usd = budget_usd
        self.run_candidate = run_candidate
        self.run_single = run_single

    @staticmethod
    def _split_csv(value: str) -> list[str]:
        return [part.strip() for part in str(value or "").split(",") if part.strip()]

    def _configured_executors(self, n: int) -> list[tuple[Any, str, float | None]]:
        """Build the candidates from settings/models.yaml, never hardcoded."""
        settings = get_settings()
        alias = str(settings.best_of_n_model or "").strip()
        if not alias:
            raise RuntimeError("P-26: no Best-of-N model configured")
        temperatures = self._split_csv(settings.best_of_n_temperatures)
        out: list[tuple[Any, str, float | None]] = []
        for index in range(max(2, n)):
            raw = temperatures[index % len(temperatures)] if temperatures else ""
            temperature: float | None = None
            if raw:
                try:
                    temperature = float(raw)
                except ValueError:
                    temperature = None
            try:
                model = get_llm(model=alias, temperature=temperature)
            except Exception:
                model = get_llm(
                    model=alias, require_tools=False, temperature=temperature
                )
            out.append((model, alias, temperature))
        return out

    @staticmethod
    def _price(alias: str, input_tokens: int, output_tokens: int) -> float:
        """Price an alias through ``models.yaml`` (``pricing.yaml`` is id-keyed)."""
        try:
            model_id = str(resolve_model(None, alias).model_id or alias)
        except Exception:
            model_id = alias
        return price_usd(model_id, input_tokens, output_tokens)

    def _estimate_cost(self, aliases: list[str]) -> float:
        """Estimated USD of one fan-out over ``aliases``."""
        return sum(
            self._price(alias, EST_INPUT_TOKENS, EST_OUTPUT_TOKENS) for alias in aliases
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
                    or self._price(alias, input_tokens, output_tokens)
                ),
            )
        except Exception as exc:
            logger.warning("best-of-n executor %s failed (P-26): %s", alias, exc)
            return ExecutorCandidate(
                alias=alias, diff="", error=str(exc), output=str(exc)
            )

    async def _run_single(
        self, plan: Any, criteria: list[str]
    ) -> tuple[BestOfNResult, list[str]]:
        """Cost-driven degrade: one regular executor, no parallel fan-out."""
        alias = str(get_settings().best_of_n_model or "").strip()
        result: dict[str, Any] = {}
        if self.run_single is not None:
            result = await self.run_single(plan, criteria)
        else:
            models = self.executors or self._configured_executors(2)
            model, alias, _ = models[0]
            result = await self.run_candidate(model, None) if self.run_candidate else {}
        candidate = ExecutorCandidate(
            alias=alias,
            diff=str(result.get("diff") or result.get("output") or ""),
            output=str(result.get("output") or ""),
            tools_used=[str(name) for name in result.get("tools_used", [])],
            cost_usd=float(result.get("cost_usd", 0.0) or 0.0),
        )
        return (
            BestOfNResult(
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
        n: int | None = None,
        budget_usd: float = 0.10,
    ) -> BestOfNResult:
        """Run the fan-out and return the deterministic winner.

        ``budget_usd`` uses the same ``0.10`` sentinel convention as P-23:
        the default resolves to the P-26 threshold, while an explicit value
        becomes the pre-launch cost cap.
        """
        settings = get_settings()
        cap = (
            float(settings.best_of_n_budget_threshold_usd)
            if budget_usd == 0.10
            else float(budget_usd)
        )
        requested_n = int(settings.best_of_n_n) if n is None else int(n)
        executors = self.executors or self._configured_executors(requested_n)
        aliases = [alias for _, alias, _ in executors]

        with timed_span(
            span_type="agent.best_of_n",
            name="agent.best_of_n",
            attributes={
                "best_of_n.n": len(executors),
                "best_of_n.models": aliases,
                "best_of_n.budget_usd": cap,
                "agent.execute.parallel": len(executors) > 1,
            },
        ) as span:
            estimated = self._estimate_cost(aliases)
            span["best_of_n.estimated_cost"] = estimated
            if estimated > cap:
                span["best_of_n.degraded"] = "true"
                result, used = await self._run_single(plan, criteria)
                span["best_of_n.models"] = used
                span["best_of_n.verdict"] = result.verdict
                span["best_of_n.winner_idx"] = result.winner_idx or 0
                best_of_n_metrics.add_cost(result.cost_usd)
                best_of_n_metrics.count_verdict(result.verdict)
                return result

            span["best_of_n.degraded"] = "false"
            attempts = await asyncio.gather(
                *[
                    self._run_one(model, alias, temperature, plan, criteria)
                    for model, alias, temperature in executors
                ],
                return_exceptions=True,
            )
            candidates: list[ExecutorCandidate] = []
            for index, attempt in enumerate(attempts):
                if isinstance(attempt, ExecutorCandidate):
                    candidates.append(attempt)
                else:
                    candidates.append(
                        ExecutorCandidate(
                            alias=aliases[index],
                            diff="",
                            error=str(attempt),
                            output=str(attempt),
                        )
                    )
            valid = [candidate for candidate in candidates if not candidate.error]
            if not valid:
                result = BestOfNResult(
                    verdict="all_failed",
                    candidates=candidates,
                    cost_usd=sum(candidate.cost_usd for candidate in candidates),
                    criteria=list(criteria),
                )
            else:
                scores = [
                    match_score(candidate.diff, criteria) for candidate in candidates
                ]
                best = max(scores)
                winner_idx = scores.index(best)
                tie_break = scores.count(best) > 1
                result = BestOfNResult(
                    verdict="pass",
                    winner_idx=winner_idx,
                    winner=candidates[winner_idx],
                    candidates=candidates,
                    cost_usd=sum(candidate.cost_usd for candidate in candidates),
                    criteria=list(criteria),
                    tie_break=tie_break,
                    scores=scores,
                )
                span["best_of_n.winner_idx"] = winner_idx
                if tie_break:
                    span["best_of_n.tie_break"] = "true"
                    best_of_n_metrics.count_tie_break()

            span["best_of_n.verdict"] = result.verdict
            best_of_n_metrics.add_cost(result.cost_usd)
            best_of_n_metrics.count_verdict(result.verdict)
            return result


__all__ = ["BestOfNExecutor", "BestOfNResult", "ExecutorCandidate", "match_score"]
