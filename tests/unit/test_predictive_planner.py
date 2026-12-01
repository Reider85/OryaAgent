"""Unit tests for P-22 — predictive planner, Heat Cache warmup and DPO."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.api.metrics import _render_heat_metrics, _render_predictive_metrics
from app.core.config import clear_settings_cache, get_settings
from app.core.dfc.dfc import DFC
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.workflow.dpo_trainer import DPOTrainer, set_dpo_trainer
from app.core.workflow.predictive_metrics import (
    get_predictive_stats,
    reset_predictive_stats,
)
from app.core.workflow.predictive_planner import (
    PredictivePlanner,
    _hint_key,
    get_predictive_planner,
    set_predictive_planner,
)

_MANAGED_ENV_VARS = frozenset(
    {
        "PREDICTIVE_PLANNER_ENABLED",
        "PREDICTIVE_PLANNER_MODEL",
        "PREDICTIVE_PLANNER_TICK_S",
        "PREDICTIVE_CONFIDENCE_THRESHOLD",
        "PREDICTIVE_HEAT_TTL_S",
        "PREDICTIVE_FALSE_POSITIVE_PENALTY",
        "PREDICTIVE_DPO_INTERVAL",
        "SYMBOLIC_SHORTCUT_ENABLED",
    }
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings, planner singleton, spans and process-local counters."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    clear_settings_cache()
    reset_predictive_stats()
    clear_span_buffer()
    set_predictive_planner(None)
    set_dpo_trainer(None)
    yield
    set_predictive_planner(None)
    set_dpo_trainer(None)
    clear_span_buffer()
    reset_predictive_stats()
    clear_settings_cache()


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PREDICTIVE_PLANNER_ENABLED", "true")
    monkeypatch.setenv("PREDICTIVE_PLANNER_TICK_S", "0.01")
    clear_settings_cache()


class FakeModel:
    """Chat model double with a fixed prediction payload."""

    def __init__(self, payload: dict[str, Any] | None = None, *, error: bool = False):
        self.payload = payload or {
            "predicted_prompt": "fix the failing test",
            "confidence": 0.9,
            "prefetch_hints": ["auth token"],
            "expected_tier": "tournament",
        }
        self.error = error
        self.messages: list[list[Any]] = []

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.messages.append(messages)
        if self.error:
            raise RuntimeError("ollama offline")
        return AIMessage(
            content=json.dumps(self.payload),
            usage_metadata={
                "input_tokens": 10,
                "output_tokens": 20,
                "total_tokens": 30,
            },
        )


class FakeLookup:
    """Async prefetch double; signals when a hint was resolved."""

    def __init__(self, event: asyncio.Event | None = None) -> None:
        self.calls: list[str] = []
        self.event = event

    async def __call__(self, hint: str) -> list[dict[str, str]]:
        self.calls.append(hint)
        if self.event is not None:
            self.event.set()
        return [{"source": hint, "content": "cached context"}]


def _planner(**kwargs: Any) -> tuple[PredictivePlanner, FakeModel, DFC]:
    model = FakeModel(kwargs.pop("model", None))
    dfc = DFC()
    planner = PredictivePlanner(
        llm=model,
        dfc=dfc,
        dpo=DPOTrainer(interval=100, dataset_path=kwargs.pop("dataset", None)),
        lsp_lookup=kwargs.pop("lsp", FakeLookup()),
        ukb_lookup=kwargs.pop("ukb", FakeLookup()),
        memory_lookup=kwargs.pop("memory", FakeLookup()),
        **kwargs,
    )
    return planner, model, dfc


async def test_disabled_by_default_does_nothing() -> None:
    planner, model, dfc = _planner()
    assert get_settings().predictive_planner_enabled is False
    assert planner.start() is None
    assert await planner.feedback("actual", "predicted") is None
    assert not model.messages
    assert not dfc.heat.cache
    assert not dfc.hot


async def test_start_runs_tick_warms_heat_and_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    event = asyncio.Event()
    lookup = FakeLookup(event)
    planner, model, dfc = _planner(lsp=lookup)
    assert await planner.feedback("refactor the auth module") is None

    task = planner.start()
    assert task is not None
    assert planner.running
    await asyncio.wait_for(event.wait(), timeout=1)
    await asyncio.sleep(0.05)
    await planner.stop()
    assert not planner.running

    prediction = planner.last_prediction()
    assert prediction is not None
    assert prediction.predicted_prompt == "fix the failing test"
    assert prediction.expected_tier == "large"
    assert dfc.heat.get_stats()["size"] > 0
    assert get_predictive_stats()["warms"] > 0


async def test_low_confidence_never_warms(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    payload = {
        "predicted_prompt": "guess",
        "confidence": 0.3,
        "prefetch_hints": ["x"],
        "expected_tier": "small",
    }
    planner, _model, dfc = _planner(model=payload)
    await planner.feedback("some prompt")
    await planner._tick()
    assert not dfc.heat.cache
    assert get_predictive_stats()["warms"] == 0


async def test_feedback_hit_promotes_heat_and_miss_penalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    planner, _model, dfc = _planner()
    await planner.feedback("original prompt")
    prediction = await planner._predict_next()
    assert prediction is not None
    dfc.heat.put(_hint_key("auth token", "lsp"), "warmed", ttl_s=300)

    match = await planner.feedback(
        prediction.predicted_prompt, prediction.predicted_prompt
    )
    assert match is True
    assert dfc.hot[_hint_key("auth token", "lsp")] == "warmed"
    assert get_predictive_stats()["hits"] == 1
    assert get_predictive_stats()["promotions"] == 1

    second = await planner._predict_next()
    assert second is not None
    penalty = get_settings().predictive_false_positive_penalty
    assert (
        await planner.feedback("different prompt", prediction.predicted_prompt) is False
    )
    third = await planner._predict_next()
    assert third is not None
    assert third.confidence == pytest.approx(second.confidence * penalty)
    assert get_predictive_stats()["misses"] == 1


async def test_prediction_and_feedback_spans(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    planner, _model, _dfc = _planner()
    await planner.feedback("trace this")
    prediction = await planner._predict_next()
    assert prediction is not None
    await planner.feedback("fix the failing test", prediction.predicted_prompt)
    spans = [span.to_dict() for span in get_span_buffer()]
    predict_spans = [s for s in spans if s["span_type"] == "predictive_planner.predict"]
    assert any("prediction.confidence" in s["attributes"] for s in predict_spans)
    assert any("prediction.match" in s["attributes"] for s in predict_spans)


async def test_no_pii_reaches_the_prediction_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    planner, model, _dfc = _planner()
    await planner.feedback(
        "user alice@example.com at /home/alice called +1 415 555 2671 token sk-abcdef123456"
    )
    await planner._predict_next()
    assert model.messages
    rendered = str(model.messages[0])
    assert "alice@example.com" not in rendered
    assert "sk-abcdef123456" not in rendered
    assert "<email>" in rendered
    assert "<secret>" in rendered
    assert "<home>" in rendered


async def test_tick_errors_are_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    model = FakeModel(error=True)
    planner = PredictivePlanner(llm=model, dfc=DFC())
    await planner.feedback("prompt")
    task = planner.start()
    assert task is not None
    await asyncio.sleep(0.05)
    await planner.stop()
    assert get_predictive_stats()["errors"] >= 1
    assert task.done()


async def test_dpo_updates_weights_after_interval(tmp_path: Path) -> None:
    dataset = tmp_path / "preferences.jsonl"
    trainer = DPOTrainer(interval=2, dataset_path=dataset)
    assert await trainer.record("same", "same", 0.9) is False
    assert await trainer.record("same", "SAME ", 0.9) is True
    assert trainer.weight == pytest.approx(1.25)
    assert trainer.updates == 1
    assert dataset.exists()
    assert get_predictive_stats()["dpo_updates"] == 1
    assert await trainer.record("different", "actual") is True
    assert await trainer.record("different", "actual") is True
    assert trainer.weight == pytest.approx(0.5)


async def test_session_feedback_hook_forwards_last_prediction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    from app.api import sessions

    class FakePlanner:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        def last_prediction(self) -> Any:
            return type("Prediction", (), {"predicted_prompt": "predicted"})()

        async def feedback(self, actual: str, predicted: str | None) -> bool:
            self.calls.append((actual, predicted))
            return True

    planner = FakePlanner()
    monkeypatch.setattr(
        "app.core.workflow.predictive_planner.get_predictive_planner",
        lambda: planner,
    )
    await sessions._record_predictive_feedback("actual prompt")
    assert planner.calls == [("actual prompt", "predicted")]

    async def _boom(actual: str, predicted: str | None) -> bool:
        raise RuntimeError("planner gone")

    planner.feedback = _boom  # type: ignore[assignment]
    await sessions._record_predictive_feedback("actual prompt")


def test_predict_debug_endpoint_when_disabled(client: Any) -> None:
    response = client.post("/sessions/any-session/predict")
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["prediction"] is None


def test_metrics_and_singleton_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    reset_predictive_stats()
    assert "orya_predictive_planner_miss_total" in "\n".join(
        _render_predictive_metrics()
    )
    assert "orya_dfc_heat_hit_rate" in "\n".join(_render_heat_metrics())
    assert get_predictive_planner() is get_predictive_planner()
    set_predictive_planner(None)
