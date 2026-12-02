"""Unit tests for the P-26 Best-of-N executor."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from app.core.config import clear_settings_cache, get_settings
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.workflow import best_of_n_metrics
from app.core.workflow.best_of_n import BestOfNExecutor, match_score
from app.core.workflow.state import Plan

PLAN = Plan(
    steps=["read", "edit"],
    criteria=["tests pass", "no lint errors"],
    prefetch_hints=[],
    tier="tournament",
)


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("ORYA_") or key.startswith("BEST_OF_N_"):
            monkeypatch.delenv(key, raising=False)
    clear_settings_cache()
    clear_span_buffer()
    best_of_n_metrics.reset_best_of_n_stats()
    yield
    clear_settings_cache()
    clear_span_buffer()
    best_of_n_metrics.reset_best_of_n_stats()


class FakeModel:
    """Minimal chat model for the standalone (no-callback) path."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    async def ainvoke(self, messages: list[Any]) -> Any:
        self.calls += 1
        from types import SimpleNamespace

        return SimpleNamespace(
            content=self.text,
            usage_metadata={"input_tokens": 10, "output_tokens": 5},
        )


class FakeDFC:
    """Snapshot seam: each snapshot owns its own hot dict."""

    def __init__(self) -> None:
        self.hot: dict[str, str] = {"shared": "original"}
        self.snapshots: list[FakeDFC] = []

    def snapshot(self) -> FakeDFC:
        clone = FakeDFC()
        clone.hot = dict(self.hot)
        self.snapshots.append(clone)
        return clone


def _spans(span_type: str) -> list[Any]:
    return [record for record in get_span_buffer() if record.span_type == span_type]


def _executors(count: int = 2) -> list[tuple[Any, str, float | None]]:
    return [
        (FakeModel(f"candidate-{index}"), f"alias-{index}", None)
        for index in range(count)
    ]


async def test_two_parallel_executors_and_deterministic_winner() -> None:
    active = 0
    peak = 0
    snapshots: list[Any] = []

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        snapshots.append(snapshot)
        await asyncio.sleep(0)
        active -= 1
        text = getattr(model, "text", "")
        return {
            "diff": "tests pass, no lint errors" if text == "candidate-1" else "nope",
            "output": "ok",
            "tools_used": ["read"],
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_usd": 0.001,
        }

    executor = BestOfNExecutor(executors=_executors(), run_candidate=run_candidate)
    result = await executor.run(PLAN, PLAN.criteria)
    assert result.verdict == "pass"
    assert result.winner_idx == 1
    assert result.winner is not None and result.winner.alias == "alias-1"
    assert result.scores == [0.0, 1.0]
    assert len(result.candidates) == 2
    assert peak == 2
    span = _spans("agent.best_of_n")[0]
    assert span.attributes["best_of_n.n"] == 2
    assert span.attributes["best_of_n.models"] == ["alias-0", "alias-1"]
    assert span.attributes["best_of_n.winner_idx"] == 1
    assert span.attributes["agent.execute.parallel"] is True
    stats = best_of_n_metrics.get_best_of_n_stats()
    assert stats["verdicts"]["pass"] == 1
    assert stats["tie_breaks"] == 0


async def test_match_score_is_pure_and_deterministic() -> None:
    first = match_score("All tests pass; no lint errors", PLAN.criteria)
    second = match_score("All tests pass; no lint errors", PLAN.criteria)
    assert first == second
    assert 0.0 <= first <= 1.0
    assert match_score("anything", []) == 0.0
    assert match_score("", PLAN.criteria) == 0.0
    assert match_score("tests pass and no lint errors", PLAN.criteria) == 1.0


async def test_exact_tie_prefers_first_executor() -> None:
    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        return {"diff": "tests pass, no lint errors", "cost_usd": 0.001}

    executor = BestOfNExecutor(executors=_executors(), run_candidate=run_candidate)
    result = await executor.run(PLAN, PLAN.criteria)
    assert result.winner_idx == 0
    assert result.tie_break is True
    assert best_of_n_metrics.get_best_of_n_stats()["tie_breaks"] == 1
    assert _spans("agent.best_of_n")[0].attributes["best_of_n.tie_break"] == "true"


async def test_each_executor_gets_private_dfc_snapshot() -> None:
    dfc = FakeDFC()
    snapshots: list[Any] = []

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        snapshots.append(snapshot)
        snapshot.hot["shared"] = getattr(model, "text", "")
        return {"diff": "ok", "cost_usd": 0.001}

    executor = BestOfNExecutor(
        executors=_executors(),
        dfc=dfc,
        run_candidate=run_candidate,
    )
    result = await executor.run(PLAN, PLAN.criteria)
    assert result.verdict == "pass"
    assert len(set(map(id, snapshots))) == 2
    assert dfc.hot["shared"] == "original"
    assert [snapshot.hot["shared"] for snapshot in snapshots] == [
        "candidate-0",
        "candidate-1",
    ]


async def test_cost_degrade_happens_before_any_executor() -> None:
    calls: list[str] = []

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        calls.append("candidate")
        return {"diff": "x"}

    async def run_single(plan: Any, criteria: list[str]) -> dict[str, Any]:
        calls.append("single")
        return {"diff": "single diff", "cost_usd": 0.0005}

    executor = BestOfNExecutor(
        executors=[(FakeModel("x"), "claude-sonnet-3.5", None) for _ in range(2)],
        run_candidate=run_candidate,
        run_single=run_single,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=0.000001)
    assert result.degraded and result.verdict == "degraded"
    assert calls == ["single"]
    span = _spans("agent.best_of_n")[0]
    assert span.attributes["best_of_n.degraded"] == "true"
    assert best_of_n_metrics.get_best_of_n_stats()["verdicts"]["degraded"] == 1


async def test_failed_candidate_stays_in_result_without_winning() -> None:
    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        if getattr(model, "text", "") == "candidate-0":
            raise RuntimeError("boom")
        return {"diff": "tests pass, no lint errors", "cost_usd": 0.001}

    executor = BestOfNExecutor(executors=_executors(), run_candidate=run_candidate)
    result = await executor.run(PLAN, PLAN.criteria)
    assert result.winner_idx == 1
    assert result.candidates[0].error == "boom"
    assert result.verdict == "pass"


async def test_all_executors_fail_returns_all_failed() -> None:
    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    executor = BestOfNExecutor(executors=_executors(), run_candidate=run_candidate)
    result = await executor.run(PLAN, PLAN.criteria)
    assert result.verdict == "all_failed"
    assert len(result.candidates) == 2
    assert best_of_n_metrics.get_best_of_n_stats()["verdicts"]["all_failed"] == 1


async def test_standalone_path_calls_models_directly() -> None:
    models = [
        FakeModel("nope"),
        FakeModel("tests pass, no lint errors"),
    ]
    executor = BestOfNExecutor(
        executors=[(model, f"a{index}", None) for index, model in enumerate(models)]
    )
    result = await executor.run(PLAN, PLAN.criteria)
    assert result.verdict == "pass"
    assert result.winner_idx == 1
    assert all(model.calls == 1 for model in models)


def test_settings_defaults() -> None:
    settings = get_settings()
    assert settings.best_of_n_enabled is True
    assert settings.best_of_n_n == 2
    assert settings.best_of_n_budget_threshold_usd == 0.05
    assert settings.best_of_n_model == "claude-sonnet-3.5"
    assert settings.best_of_n_temperatures == "0.3,0.7"
