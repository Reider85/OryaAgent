"""Unit tests for P-11 — shadow counters on Prometheus /metrics."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.core.shadow_traffic as shadow_module
from app.core.config import clear_settings_cache
from app.core.experiments import Assignment, Experiment, Variant
from app.core.shadow_traffic import ShadowRequest, reset_shadow_stats

_MANAGED_ENV_VARS = frozenset({"SHADOW_TRAFFIC_ENABLED", "SHADOW_MAX_COST_USD"})


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("ORYA_SHADOW_TRAFFIC_ENABLED", "true")
    monkeypatch.setenv("ORYA_SHADOW_MAX_COST_USD", "0.01")
    clear_settings_cache()
    reset_shadow_stats()
    yield
    reset_shadow_stats()
    clear_settings_cache()


def test_shadow_metric_headers_always_present(client: TestClient):
    body = client.get("/metrics").text
    for metric, kind in (
        ("orya_shadow_runs_total", "counter"),
        ("orya_shadow_degraded_total", "counter"),
        ("orya_shadow_duration_ms", "gauge"),
        ("orya_shadow_cost_usd", "counter"),
        ("orya_shadow_event_log_failures_total", "counter"),
    ):
        assert f"# TYPE {metric} {kind}" in body


async def test_shadow_metrics_report_degraded_run(client: TestClient, monkeypatch):
    async def fake_experiment(_: str) -> Experiment:
        return Experiment(
            experiment_id="checkout",
            variants=(Variant(name="a"), Variant(name="b", prompt_version="v2")),
        )

    monkeypatch.setattr(shadow_module, "get_experiment", fake_experiment)
    monkeypatch.setattr(shadow_module, "price_usd", lambda *args: 0.5)

    await shadow_module._run_shadow(
        ShadowRequest(
            turn_id="turn-metrics",
            session_id="s-1",
            user_input="hi",
            assignment=Assignment(
                experiment_id="checkout",
                variant=Variant(name="a"),
                sticky_key_hash="deadbeef",
            ),
            primary_model="primary",
            primary_provider=None,
            primary_prompt_version=None,
            workspace=None,
        )
    )

    body = client.get("/metrics").text
    assert 'orya_shadow_runs_total{variant="b",status="degraded"} 1' in body
    assert 'orya_shadow_degraded_total{reason="over_budget"} 1' in body
    assert 'orya_shadow_cost_usd{variant="b"} 0.500000' in body
