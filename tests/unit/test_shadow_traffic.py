"""Unit tests for P-11 — shadow-traffic dual prompt-version runs.

The LLM and graph seams are mocked: these tests prove isolation, silent
degradation and the dual event log without contacting a provider.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import app.core.shadow_traffic as shadow_module
from app.core.agent import TurnResult
from app.core.config import clear_settings_cache, get_settings
from app.core.cost_tracker import get_cost_identity, set_cost_identity
from app.core.experiments import Assignment, Experiment, Variant
from app.core.observability.spans import (
    clear_span_buffer,
    current_turn_trace_id,
    get_span_buffer,
)
from app.core.shadow_traffic import (
    ShadowRequest,
    _run_shadow,
    _ShadowDenyPolicy,
    get_shadow_stats,
    plan_shadow,
    record_primary_event,
    reset_shadow_stats,
    schedule_shadow,
)

_MANAGED_ENV_VARS = frozenset(
    {"SHADOW_TRAFFIC_ENABLED", "SHADOW_MAX_COST_USD", "EXPERIMENTS_CONFIG"}
)

_EXPERIMENT = Experiment(
    experiment_id="checkout",
    variants=(
        Variant(name="a", weight=0.5),
        Variant(name="b", weight=0.5, prompt_version="v2"),
    ),
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    clear_settings_cache()
    reset_shadow_stats()
    clear_span_buffer()
    yield
    reset_shadow_stats()
    clear_span_buffer()
    clear_settings_cache()


def _assignment(name: str = "a") -> Assignment:
    return Assignment(
        experiment_id="checkout",
        variant=Variant(name=name),
        sticky_key_hash="deadbeef",
    )


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORYA_SHADOW_TRAFFIC_ENABLED", "true")
    clear_settings_cache()


def _request() -> ShadowRequest:
    return ShadowRequest(
        turn_id="turn-1",
        session_id="s-1",
        user_input="please edit the config secret-user",
        assignment=_assignment(),
        primary_model="claude-sonnet-3.5",
        primary_provider="anthropic",
        primary_prompt_version=None,
        workspace=None,
    )


def _events() -> list[dict[str, Any]]:
    path = get_settings().memory_dir / "shadow_events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def test_disabled_by_default_does_not_schedule(monkeypatch: pytest.MonkeyPatch):
    assert get_settings().shadow_traffic_enabled is False
    assert (
        schedule_shadow(session_id="s-1", user_input="hi", assignment=_assignment())
        is None
    )
    assert _events() == []


async def test_plan_uses_first_non_assigned_variant(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch)

    async def fake_experiment(_: str) -> Experiment:
        return _EXPERIMENT

    monkeypatch.setattr(shadow_module, "get_experiment", fake_experiment)
    plan = await plan_shadow(_assignment(), turn_id="turn-1", primary_model="primary")
    assert plan is not None
    assert plan.shadow_variant == "b"
    assert plan.primary_variant == "a"
    assert plan.prompt_version == "v2"
    assert plan.degraded_reason == ""


async def test_plan_degrades_over_budget_before_any_call(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch)
    monkeypatch.setenv("ORYA_SHADOW_MAX_COST_USD", "0.01")
    clear_settings_cache()

    async def fake_experiment(_: str) -> Experiment:
        return _EXPERIMENT

    monkeypatch.setattr(shadow_module, "get_experiment", fake_experiment)
    monkeypatch.setattr(shadow_module, "price_usd", lambda *args: 0.5)
    plan = await plan_shadow(_assignment(), turn_id="turn-1")
    assert plan is not None
    assert plan.degraded_reason == "over_budget"
    assert plan.estimated_cost_usd == 0.5


async def test_plan_without_second_variant_is_noop(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch)

    async def fake_experiment(_: str) -> Experiment:
        return Experiment(experiment_id="checkout", variants=(Variant(name="a"),))

    monkeypatch.setattr(shadow_module, "get_experiment", fake_experiment)
    assert await plan_shadow(_assignment(), turn_id="turn-1") is None


async def test_run_shadow_is_isolated_and_logs_both_variants(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch)

    async def fake_experiment(_: str) -> Experiment:
        return _EXPERIMENT

    calls: dict[str, Any] = {}

    def fake_llm(**kwargs: Any) -> object:
        calls["llm"] = kwargs
        return object()

    def fake_graph(*args: Any, **kwargs: Any) -> object:
        calls["graph"] = (args, kwargs)
        return object()

    async def fake_run_turn(graph: Any, user_input: str, config: Any) -> TurnResult:
        calls["run"] = (user_input, config)
        return TurnResult(status="ok", reply="shadow reply")

    monkeypatch.setattr(shadow_module, "get_experiment", fake_experiment)
    monkeypatch.setattr(shadow_module, "get_llm", fake_llm)
    monkeypatch.setattr(shadow_module, "build_session_graph", fake_graph)
    monkeypatch.setattr(shadow_module, "run_turn", fake_run_turn)

    await _run_shadow(_request())
    record_primary_event(
        "turn-1",
        session_id="s-1",
        experiment_id="checkout",
        variant="a",
        status="ok",
        cost_usd=0.01,
    )

    assert calls["llm"]["trace"] is False
    assert calls["graph"][0][1] is None  # no shared checkpointer
    assert isinstance(calls["graph"][1]["policy"], _ShadowDenyPolicy)
    assert calls["run"][1]["configurable"]["thread_id"] == "shadow:turn-1"
    assert calls["run"][0] == "please edit the config secret-user"

    rows = _events()
    assert {row["role"] for row in rows} == {"primary", "shadow"}
    assert {row["turn_id"] for row in rows} == {"turn-1"}
    assert {row["primary_variant"] for row in rows} == {"a"}
    assert {row["shadow_variant"] for row in rows if row["role"] == "shadow"} == {"b"}
    assert "secret-user" not in json.dumps(rows)

    spans = [span for span in get_span_buffer() if span.span_type == "shadow.call"]
    assert len(spans) == 1
    assert spans[0].attributes["shadow.degraded"] == "false"
    assert get_shadow_stats()["runs"] == {("b", "ok"): 1}


async def test_run_failure_degrades_silently(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch)

    async def fake_experiment(_: str) -> Experiment:
        return _EXPERIMENT

    def broken_llm(**kwargs: Any) -> object:
        raise RuntimeError("provider down")

    monkeypatch.setattr(shadow_module, "get_experiment", fake_experiment)
    monkeypatch.setattr(shadow_module, "get_llm", broken_llm)

    await _run_shadow(_request())  # must never raise
    spans = [span for span in get_span_buffer() if span.span_type == "shadow.call"]
    assert spans[0].status == "error"
    assert spans[0].attributes["shadow.degraded"] == "true"
    assert get_shadow_stats()["degraded"] == {"run_failed": 1}


def test_deny_policy_blocks_every_tool() -> None:
    policy = _ShadowDenyPolicy()
    assert policy.check({"name": "write", "args": {}}).action == "deny"
    assert policy.check({"name": "read", "args": {}}).action == "deny"
    assert policy.record_session_allow("read") is None


def test_schedule_shadow_detaches_cost_and_trace(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch)
    captured: dict[str, Any] = {}

    class FakeTask:
        def add_done_callback(self, callback: Any) -> None:
            return None

    def fake_create_task(coroutine: Any) -> FakeTask:
        captured["cost_identity"] = get_cost_identity()
        captured["trace"] = current_turn_trace_id()
        coroutine.close()
        return FakeTask()

    monkeypatch.setattr(shadow_module.asyncio, "create_task", fake_create_task)
    set_cost_identity("user:secret")
    try:
        turn_id = schedule_shadow(
            session_id="s-1", user_input="hi", assignment=_assignment()
        )
    finally:
        set_cost_identity(None)

    assert turn_id is not None
    assert len(turn_id) == 16
    assert captured["cost_identity"] is None
    assert captured["trace"] is not None
