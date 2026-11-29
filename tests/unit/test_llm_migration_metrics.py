"""Unit tests for P-10 — LLM-migration counters on Prometheus /metrics."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import clear_settings_cache
from app.core.llm_migration import (
    record_outcome,
    reset_migration_state,
    resolve_migration,
)

_MANAGED_ENV_VARS = frozenset({"LLM_MIGRATION_ENABLED", "LLM_MIGRATION_CONFIG"})

_CONFIG = {
    "m_metrics": {
        "old_model": "old",
        "new_model": "new",
        "sticky_salt": "salt",
        "phase_pct": 100,
        "status": "active",
        "config": {"min_samples": 10},
    }
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_LLM_MIGRATION_ENABLED", "true")
    monkeypatch.setenv("ORYA_LLM_MIGRATION_CONFIG", json.dumps(_CONFIG))
    clear_settings_cache()
    reset_migration_state()
    yield
    reset_migration_state()
    clear_settings_cache()


def test_migration_metrics_headers_always_present(client: TestClient):
    body = client.get("/metrics").text
    for metric, kind in (
        ("orya_llm_migration_assignment_total", "counter"),
        ("orya_llm_migration_outcome_total", "counter"),
        ("orya_llm_migration_rollback_total", "counter"),
        ("orya_llm_migration_phase", "gauge"),
    ):
        assert f"# TYPE {metric} {kind}" in body


def test_migration_metrics_report_seeded_canary(client: TestClient):
    async def seed() -> None:
        selection = await resolve_migration("old", sticky_key="user:metrics")
        assert selection.in_canary
        await record_outcome("m_metrics", in_canary=True, success=True, cost_usd=0.012)

    asyncio.run(seed())
    body = client.get("/metrics").text
    assert 'orya_llm_migration_assignment_total{migration_id="m_metrics",' in body
    assert 'orya_llm_migration_outcome_total{migration_id="m_metrics",' in body
    assert 'orya_llm_migration_phase{migration_id="m_metrics"} 100' in body
