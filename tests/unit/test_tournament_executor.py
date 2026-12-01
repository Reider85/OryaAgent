"""Unit tests for the P-23 tournament executor."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from app.core.config import clear_settings_cache, get_settings
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.workflow import tournament_metrics
from app.core.workflow.state import Plan
from app.core.workflow.tournament import TournamentExecutor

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
        if (
            key.startswith("ORYA_")
            or key.startswith("TOURNAMENT_")
            or key.startswith("JUDGE_MCP_")
        ):
            monkeypatch.delenv(key, raising=False)
    clear_settings_cache()
    clear_span_buffer()
    tournament_metrics.reset_tournament_stats()
    yield
    clear_settings_cache()
    clear_span_buffer()
    tournament_metrics.reset_tournament_stats()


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

    def assemble_hot(self, plan: dict[str, Any]) -> str:
        return str(self.hot)


def _spans(span_type: str) -> list[Any]:
    return [record for record in get_span_buffer() if record.span_type == span_type]


async def test_three_parallel_executors_and_judge_winner() -> None:
    active = 0
    peak = 0
    seen: list[Any] = []

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        seen.append(snapshot)
        await asyncio.sleep(0)
        active -= 1
        return {
            "diff": f"diff from {getattr(model, 'text', '')}",
            "output": "ok",
            "tools_used": ["read"],
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_usd": 0.01,
        }

    executors = [
        (FakeModel(f"candidate-{index}"), f"alias-{index}", None) for index in range(3)
    ]
    executor = TournamentExecutor(
        executors=executors,
        judge=lambda plan, criteria, candidates: _async_return(1),
        run_candidate=run_candidate,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=0.10)
    assert result.verdict == "pass"
    assert result.winner_idx == 1
    assert result.winner is not None and result.winner.alias == "alias-1"
    assert len(result.candidates) == 3
    assert peak == 3
    tournament_span = _spans("agent.tournament")[0]
    assert tournament_span.attributes["tournament.n"] == 3
    assert tournament_span.attributes["tournament.models"] == [
        "alias-0",
        "alias-1",
        "alias-2",
    ]
    assert tournament_span.attributes["winner_idx"] == 1
    assert tournament_span.attributes["judge.model"]
    assert "judge.cost" in tournament_span.attributes
    stats = tournament_metrics.get_tournament_stats()
    assert stats["verdicts"]["pass"] == 1
    assert stats["win_rate"] == 1.0


async def test_cost_degrade_happens_before_any_executor() -> None:
    calls: list[str] = []

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        calls.append("candidate")
        return {"diff": "x"}

    async def run_single(plan: Any, criteria: list[str]) -> dict[str, Any]:
        calls.append("single")
        return {"diff": "single diff", "cost_usd": 0.001}

    executor = TournamentExecutor(
        executors=[(FakeModel("x"), "deepseek-chat", None)],
        judge=lambda plan, criteria, candidates: _async_return(0),
        run_candidate=run_candidate,
        run_single=run_single,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=0.000001)
    assert result.degraded and result.verdict == "degraded"
    assert calls == ["single"]
    span = _spans("agent.tournament")[0]
    assert span.attributes["tournament.degraded"] == "true"
    assert span.attributes["tournament.models"] == ["claude-sonnet-3.5"]
    assert tournament_metrics.get_tournament_stats()["degrades"] == 1


async def test_each_executor_gets_private_dfc_snapshot() -> None:
    dfc = FakeDFC()
    snapshots: list[Any] = []

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        snapshots.append(snapshot)
        snapshot.hot["shared"] = getattr(model, "text", "")
        return {"diff": "ok", "cost_usd": 0.001}

    executor = TournamentExecutor(
        executors=[(FakeModel(f"v{index}"), f"a{index}", None) for index in range(3)],
        judge=lambda plan, criteria, candidates: _async_return(0),
        dfc=dfc,
        run_candidate=run_candidate,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=10.0)
    assert result.verdict == "pass"
    assert len(set(map(id, snapshots))) == 3
    assert dfc.hot["shared"] == "original"
    assert [snapshot.hot["shared"] for snapshot in snapshots] == ["v0", "v1", "v2"]


async def test_disagreement_replans_are_bounded_to_two() -> None:
    judge_calls = 0
    fallback_calls = 0

    async def judge(plan: Any, criteria: list[str], candidates: list[Any]) -> int:
        nonlocal judge_calls
        judge_calls += 1
        return -1

    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        return {"diff": "diff", "cost_usd": 0.001}

    async def fallback() -> bool:
        nonlocal fallback_calls
        fallback_calls += 1
        return True

    executor = TournamentExecutor(
        executors=[(FakeModel("x"), "a", None) for _ in range(3)],
        judge=judge,
        run_candidate=run_candidate,
        symbolic_fallback=fallback,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=10.0)
    assert result.verdict == "fail"
    assert result.replans == 2
    assert judge_calls == 3
    assert fallback_calls == 1
    assert tournament_metrics.get_tournament_stats()["replans"] == 2


async def test_all_executors_fail_returns_all_failed() -> None:
    async def run_candidate(model: Any, snapshot: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    executor = TournamentExecutor(
        executors=[(FakeModel("x"), "deepseek-chat", None)],
        judge=lambda plan, criteria, candidates: _async_return(0),
        run_candidate=run_candidate,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=10.0)
    assert result.verdict == "all_failed"
    assert result.candidates == []


async def test_standalone_path_calls_models_directly() -> None:
    models = [FakeModel(f"diff-{index}") for index in range(2)]

    async def judge(plan: Any, criteria: list[str], candidates: list[Any]) -> int:
        return 1

    executor = TournamentExecutor(
        executors=[(model, f"a{index}", None) for index, model in enumerate(models)],
        judge=judge,
    )
    result = await executor.run(PLAN, PLAN.criteria, budget_usd=10.0)
    assert result.verdict == "pass"
    assert result.winner_idx == 1
    assert all(model.calls == 1 for model in models)
    assert _spans("judge.call") == []


async def _async_return(value: int) -> int:
    return value


def test_settings_defaults() -> None:
    settings = get_settings()
    assert settings.tournament_enabled is True
    assert settings.tournament_n == 3
    assert settings.tournament_max_replans == 2
    assert settings.tournament_max_cost_usd == 0.10
    assert settings.judge_mcp_enabled is False
