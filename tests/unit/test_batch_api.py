"""Unit tests for the P-20 batch HTTP API."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app.batch.jobs import get_batch_jobs
from app.batch.models import BatchResult, BatchTask
from app.batch.runner import BatchRunner as RealBatchRunner
from app.core.config import clear_settings_cache


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("ORYA_BATCH_ENABLED", "BATCH_ENABLED", "ORYA_BATCH_PARALLEL"):
        monkeypatch.delenv(key, raising=False)
    clear_settings_cache()
    get_batch_jobs().reset()
    yield
    get_batch_jobs().reset()
    clear_settings_cache()


def _prompts(path: Path) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "metadata": {"parallel": 2, "default_timeout_s": 5},
                "tasks": [
                    {"id": "a", "prompt": "first"},
                    {"id": "b", "prompt": "second"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _fake_runner_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_runner(task: BatchTask, **kwargs: Any) -> BatchResult:
        return BatchResult(id=task.id, status="pass", attempts=1, cost_usd=0.01)

    monkeypatch.setattr(
        "app.batch.runner.BatchRunner",
        lambda **kwargs: RealBatchRunner(task_runner=fake_runner),
    )
    monkeypatch.setattr(
        "app.tools._validators.validate_path", lambda value: Path(value)
    )


def test_batch_routes_registered(client: TestClient) -> None:
    paths = set(client.get("/openapi.json").json()["paths"])
    assert {
        "/sessions/{session_id}/batch/run",
        "/sessions/{session_id}/batch/run/async",
        "/batch/status/{job_id}",
        "/batch/results/{job_id}",
        "/batch/compare",
    } <= paths


def test_batch_endpoints_require_kill_switch(client: TestClient) -> None:
    response = client.post("/sessions/s1/batch/run/async", json={"input": "x.yml"})
    assert response.status_code == 503
    assert "ORYA_BATCH_ENABLED" in response.json()["detail"]


def test_async_job_status_results_and_compare(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ORYA_BATCH_ENABLED", "true")
    clear_settings_cache()
    _fake_runner_patch(monkeypatch)
    prompts = _prompts(tmp_path / "prompts.yml")
    output = tmp_path / "results.jsonl"

    started = client.post(
        "/sessions/s1/batch/run/async",
        json={"input": str(prompts), "output": str(output), "parallel": 2},
    )
    assert started.status_code == 200
    job_id = started.json()["job_id"]

    deadline = time.monotonic() + 5
    while True:
        status = client.get(f"/batch/status/{job_id}").json()
        if status["status"] in ("completed", "failed"):
            break
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert status["status"] == "completed"
    assert status["progress"] == 100

    results = client.get(f"/batch/results/{job_id}")
    assert results.status_code == 200
    rows = [json.loads(line) for line in results.text.splitlines()]
    assert [row["id"] for row in rows] == ["a", "b"]
    assert output.is_file()

    baseline = tmp_path / "baseline.jsonl"
    baseline.write_text(
        json.dumps({"id": "a", "status": "fail", "duration_ms": 100, "cost_usd": 0.5})
        + "\n",
        encoding="utf-8",
    )
    compared = client.post(
        "/batch/compare", json={"current": str(output), "baseline": str(baseline)}
    )
    assert compared.status_code == 200
    report = compared.json()
    assert report["summary"]["improved"] == 1
    assert report["per_task"][0]["status_changed"] is True


def test_sync_run_returns_summary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ORYA_BATCH_ENABLED", "true")
    clear_settings_cache()
    _fake_runner_patch(monkeypatch)
    prompts = _prompts(tmp_path / "prompts.yml")

    response = client.post(
        "/sessions/s1/batch/run",
        json={"input": str(prompts), "output": str(tmp_path / "sync.jsonl")},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["pass_rate"] == 1.0


def test_unknown_job_returns_404(client: TestClient) -> None:
    assert client.get("/batch/status/nope").status_code == 404
    assert client.get("/batch/results/nope").status_code == 404
