"""Unit tests for P-07 — ./experiments API and the session feedback endpoint."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import clear_settings_cache
from app.core.experiments import (
    Assignment,
    Variant,
    record_event,
    reset_experiment_stats,
)

_MANAGED_ENV_VARS = frozenset({"EXPERIMENTS_ENABLED", "EXPERIMENTS_CONFIG"})

_CONFIG = {
    "checkout_v2": {
        "variants": [
            {"name": "a", "weight": 0.5},
            {"name": "b", "weight": 0.5, "prompt_version": "v2"},
        ],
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


def test_list_experiments(client: TestClient):
    response = client.get("/experiments")
    assert response.status_code == 200
    assert [item["experiment_id"] for item in response.json()["items"]] == [
        "checkout_v2"
    ]


def test_get_experiment_includes_metrics_and_verdict(client: TestClient):
    response = client.get("/experiments/checkout_v2")
    assert response.status_code == 200
    body = response.json()
    assert len(body["variants"]) == 2
    assert body["metrics"] == []
    assert body["verdict"]["verdict"] == "inconclusive"


def test_get_unknown_experiment_is_404(client: TestClient):
    assert client.get("/experiments/nope").status_code == 404


def test_metrics_endpoint(client: TestClient):
    response = client.get("/experiments/checkout_v2/metrics?days=3")
    assert response.status_code == 200
    assert response.json() == {
        "experiment_id": "checkout_v2",
        "days": 3,
        "items": [],
    }


def test_assign_endpoint_returns_sticky_hash(client: TestClient):
    first = client.post("/experiments/checkout_v2/assign?sticky_key=user:42")
    second = client.post("/experiments/checkout_v2/assign?sticky_key=user:42")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["variant"] in {"a", "b"}
    assert len(first.json()["sticky_key_hash"]) == 16


def test_create_experiment_requires_variants(client: TestClient):
    response = client.post(
        "/experiments",
        json={"experiment_id": "new", "variants": []},
    )
    assert response.status_code == 400


def test_create_experiment_maps_db_failure_to_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    import app.db.experiments as db_experiments

    async def fail(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(db_experiments, "upsert_experiment", fail)
    response = client.post(
        "/experiments",
        json={
            "experiment_id": "new",
            "variants": [{"name": "a", "weight": 1}],
        },
    )
    assert response.status_code == 503


def test_session_feedback_endpoint(client: TestClient):
    asyncio.run(
        record_event(
            session_id="s-feedback",
            assignment=Assignment("checkout_v2", Variant("a"), "hash"),
            success=True,
        )
    )
    response = client.post(
        "/sessions/s-feedback/experiment/feedback", json={"rating": 1}
    )
    assert response.status_code == 200
    assert response.json() == {"session_id": "s-feedback", "recorded": True}


def test_session_feedback_without_event_is_not_an_error(client: TestClient):
    response = client.post(
        "/sessions/no-such-session/experiment/feedback", json={"rating": -1}
    )
    assert response.status_code == 200
    assert response.json()["recorded"] is False
