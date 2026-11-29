"""Unit tests for P-07 — A/B counters on the Prometheus /metrics endpoint."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import clear_settings_cache
from app.core.experiments import (
    assign,
    record_event,
    reset_experiment_stats,
    set_feedback,
)

_MANAGED_ENV_VARS = frozenset({"EXPERIMENTS_ENABLED", "EXPERIMENTS_CONFIG"})

_CONFIG = {
    "exp_metrics": {
        "variants": [{"name": "a", "weight": 1}, {"name": "b", "weight": 1}],
        "sequential_config": {"alpha": 0.05, "min_samples": 2},
    }
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_EXPERIMENTS_ENABLED", "true")
    monkeypatch.setenv("ORYA_EXPERIMENTS_CONFIG", json.dumps(_CONFIG))
    clear_settings_cache()
    reset_experiment_stats()
    yield
    reset_experiment_stats()
    clear_settings_cache()


def test_experiment_metrics_headers_always_present(client: TestClient):
    body = client.get("/metrics").text
    for metric in (
        "orya_experiment_assignment_total",
        "orya_experiment_outcome_total",
        "orya_experiment_cost_usd",
        "orya_experiment_feedback_total",
    ):
        assert f"# TYPE {metric} counter" in body


def test_experiment_metrics_report_seeded_events(client: TestClient):
    async def seed() -> None:
        assignment = await assign("exp_metrics", "user:seed")
        assert assignment is not None
        await record_event(
            session_id="s-metrics",
            assignment=assignment,
            success=True,
            cost_usd=0.025,
            steps=2,
        )
        await set_feedback("s-metrics", 1)

    asyncio.run(seed())
    body = client.get("/metrics").text
    assert 'orya_experiment_assignment_total{experiment_id="exp_metrics",' in body
    assert 'orya_experiment_outcome_total{experiment_id="exp_metrics",' in body
    assert 'orya_experiment_cost_usd{experiment_id="exp_metrics"' in body
    assert 'orya_experiment_feedback_total{experiment_id="exp_metrics"' in body
