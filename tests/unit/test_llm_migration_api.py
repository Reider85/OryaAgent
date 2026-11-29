"""Unit tests for P-10 — /llm-migrations admin API."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import clear_settings_cache
from app.core.llm_migration import reset_migration_state

_MANAGED_ENV_VARS = frozenset({"LLM_MIGRATION_ENABLED", "LLM_MIGRATION_CONFIG"})

_CONFIG = {
    "m1": {
        "old_model": "claude-sonnet-3.5",
        "new_model": "claude-sonnet-3.7",
        "sticky_salt": "salt",
        "phase_pct": 0,
        "status": "prepared",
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


def _fake_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "migration_id": "m1",
        "old_model": "claude-sonnet-3.5",
        "new_model": "claude-sonnet-3.7",
        "old_provider": None,
        "new_provider": None,
        "sticky_salt": "salt",
        "phase_pct": 0,
        "status": "prepared",
        "config": {},
    }
    row.update(overrides)
    return row


def test_list_and_get_config_definitions(client: TestClient):
    response = client.get("/llm-migrations")
    assert response.status_code == 200
    assert [item["migration_id"] for item in response.json()["items"]] == ["m1"]
    detail = client.get("/llm-migrations/m1")
    assert detail.status_code == 200
    assert detail.json()["old_model"] == "claude-sonnet-3.5"
    assert "stats" in detail.json()


def test_unknown_migration_is_404(client: TestClient):
    assert client.get("/llm-migrations/nope").status_code == 404
    assert (
        client.post("/llm-migrations/nope/ramp", json={"phase_pct": 1}).status_code
        == 404
    )
    assert client.post("/llm-migrations/nope/rollback").status_code == 404


def test_bucket_debug_is_sticky_and_pii_free(client: TestClient):
    first = client.get("/llm-migrations/m1/bucket?sticky_key=user:alice")
    second = client.get("/llm-migrations/m1/bucket?sticky_key=user:alice")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(first.json()["sticky_key_hash"]) == 16
    assert "alice" not in first.text


def test_ramp_rejects_invalid_and_backward_phases(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    assert (
        client.post("/llm-migrations/m1/ramp", json={"phase_pct": 17}).status_code
        == 400
    )
    config = json.loads(json.dumps(_CONFIG))
    config["m1"]["phase_pct"] = 50
    monkeypatch.setenv("ORYA_LLM_MIGRATION_CONFIG", json.dumps(config))
    clear_settings_cache()
    response = client.post("/llm-migrations/m1/ramp", json={"phase_pct": 25})
    assert response.status_code == 400


def test_create_and_ramp_with_fake_db(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    import app.db.llm_migration as db_module

    async def fake_upsert(migration_id: str, **kwargs: Any) -> dict[str, Any]:
        return _fake_row(migration_id=migration_id, **kwargs)

    async def fake_set_phase(migration_id: str, phase_pct: int, **kwargs: Any):
        return _fake_row(phase_pct=phase_pct, status="active")

    monkeypatch.setattr(db_module, "upsert_migration", fake_upsert)
    monkeypatch.setattr(db_module, "set_phase", fake_set_phase)
    created = client.post(
        "/llm-migrations",
        json={
            "migration_id": "m2",
            "old_model": "old",
            "new_model": "new",
            "sticky_salt": "salt",
        },
    )
    assert created.status_code == 201
    assert created.json()["migration_id"] == "m2"
    ramped = client.post("/llm-migrations/m1/ramp", json={"phase_pct": 5})
    assert ramped.status_code == 200
    assert ramped.json()["phase_pct"] == 5


def test_create_maps_db_failure_to_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    import app.db.llm_migration as db_module

    async def broken_upsert(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("db down")

    monkeypatch.setattr(db_module, "upsert_migration", broken_upsert)
    response = client.post(
        "/llm-migrations",
        json={"migration_id": "m2", "old_model": "old", "new_model": "new"},
    )
    assert response.status_code == 503


def test_rollback_endpoint(client: TestClient):
    response = client.post("/llm-migrations/m1/rollback")
    assert response.status_code == 200
    assert response.json()["status"] == "rolled_back"
    assert response.json()["phase_pct"] == 0
