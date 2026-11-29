"""Unit tests for P-10 — sticky LLM canary, snapshots and rollback.

The database is intentionally absent: the core seam must degrade to config /
in-memory state and never fail the turn (PROD priority postulate).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.core.config import clear_settings_cache
from app.core.llm_migration import (
    MigrationSpec,
    bucket_for,
    get_migration,
    get_migration_stats,
    list_migrations,
    migration_span_context,
    peek_migration_attrs,
    record_outcome,
    reset_migration_state,
    resolve_migration,
    rollback_migration,
)
from app.core.observability.spans import clear_span_buffer, get_span_buffer

_MANAGED_ENV_VARS = frozenset(
    {"LLM_MIGRATION_ENABLED", "LLM_MIGRATION_CONFIG", "RLS_ENABLED", "TENANT_POLICIES"}
)

_MIGRATION = {
    "m1": {
        "old_model": "claude-sonnet-3.5",
        "new_model": "claude-sonnet-3.7",
        "old_provider": "anthropic",
        "new_provider": "anthropic",
        "sticky_salt": "salt",
        "phase_pct": 100,
        "status": "active",
        "config": {"min_samples": 2, "error_rate_delta": 0.05, "cost_ratio": 10.0},
    }
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_migration_state()
    clear_span_buffer()
    yield
    reset_migration_state()
    clear_span_buffer()
    clear_settings_cache()


def _enable(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any] | None = None
) -> None:
    monkeypatch.setenv("ORYA_LLM_MIGRATION_ENABLED", "true")
    if config is not None:
        monkeypatch.setenv("ORYA_LLM_MIGRATION_CONFIG", json.dumps(config))
    clear_settings_cache()


# --- config resolution --------------------------------------------------------


async def test_disabled_by_default_is_a_noop(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch, _MIGRATION)
    monkeypatch.setenv("ORYA_LLM_MIGRATION_ENABLED", "false")
    clear_settings_cache()
    selection = await resolve_migration(
        "claude-sonnet-3.5", "anthropic", sticky_key="user:alice", session_id="s1"
    )
    assert selection.model == "claude-sonnet-3.5"
    assert selection.provider == "anthropic"
    assert selection.migration_id == ""
    assert list(get_span_buffer()) == []
    assert get_migration_stats()["assignments"] == {}


async def test_yaml_and_env_config_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    (tmp_path / "config.yaml").write_text(
        "llm_migration:\n"
        "  yaml_mig:\n"
        "    old_model: old-yaml\n"
        "    new_model: new-yaml\n",
        encoding="utf-8",
    )
    _enable(monkeypatch, _MIGRATION)
    definitions = await list_migrations()
    assert {item.migration_id for item in definitions} >= {"m1", "yaml_mig"}
    yaml_definition = await get_migration("yaml_mig")
    assert yaml_definition is not None and yaml_definition.new_model == "new-yaml"


async def test_invalid_definitions_are_ignored(monkeypatch: pytest.MonkeyPatch):
    _enable(
        monkeypatch,
        {
            "bad_phase": {**_MIGRATION["m1"], "phase_pct": 17},
            "good": _MIGRATION["m1"],
        },
    )
    assert [item.migration_id for item in await list_migrations()] == ["good"]


# --- sticky canary ------------------------------------------------------------


async def test_phase_100_switches_all_traffic_without_raw_pii(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch, _MIGRATION)
    first = await resolve_migration(
        "claude-sonnet-3.5", "anthropic", sticky_key="user:alice", session_id="s1"
    )
    second = await resolve_migration(
        "claude-sonnet-3.5", "anthropic", sticky_key="user:alice", session_id="s1"
    )
    assert first.model == second.model == "claude-sonnet-3.7"
    assert first.in_canary and second.in_canary
    assert first.sticky_key_hash == second.sticky_key_hash
    assert "alice" not in first.sticky_key_hash
    for span in get_span_buffer():
        assert "alice" not in str(span.attributes)
        if span.span_type == "llm.migration.select":
            assert span.attributes["llm.migration.phase"] == 100


async def test_phase_1_splits_canary_and_control(
    monkeypatch: pytest.MonkeyPatch,
):
    config = json.loads(json.dumps(_MIGRATION))
    config["m1"]["phase_pct"] = 1
    _enable(monkeypatch, config)
    spec = await get_migration("m1")
    assert spec is not None
    keys = [f"user:{index}" for index in range(200)]
    canary_key = next(
        key for key in keys if bucket_for(spec, key)[0] < spec.phase_pct / 100.0
    )
    control_key = next(
        key for key in keys if bucket_for(spec, key)[0] >= spec.phase_pct / 100.0
    )
    canary = await resolve_migration("claude-sonnet-3.5", sticky_key=canary_key)
    control = await resolve_migration("claude-sonnet-3.5", sticky_key=control_key)
    assert canary.model == "claude-sonnet-3.7" and canary.in_canary
    assert control.model == "claude-sonnet-3.5" and not control.in_canary
    stats = get_migration_stats()
    assert stats["assignments"][("m1", 1, "canary")] == 1
    assert stats["assignments"][("m1", 1, "control")] == 1


async def test_explicit_model_override_wins(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch, _MIGRATION)
    selection = await resolve_migration(
        "claude-haiku-3.5", sticky_key="user:alice", session_id="s1"
    )
    assert selection.model == "claude-haiku-3.5"
    assert selection.migration_id == ""


# --- snapshots and rollback ---------------------------------------------------


async def test_snapshot_taken_before_switch_and_restored_on_rollback(
    monkeypatch: pytest.MonkeyPatch,
):
    import app.db.llm_migration as db_module

    stored: dict[str, Any] = {}

    async def fake_insert(migration_id, session_id, **kwargs):
        stored[session_id] = {"migration_id": migration_id, **kwargs, "in_canary": True}
        return stored[session_id]

    async def fake_get(migration_id, session_id):
        return stored.get(session_id)

    async def fake_mark(migration_id):
        return {"migration_id": migration_id, "phase_pct": 0, "status": "rolled_back"}

    monkeypatch.setattr(db_module, "insert_snapshot", fake_insert)
    monkeypatch.setattr(db_module, "get_snapshot", fake_get)
    monkeypatch.setattr(db_module, "mark_rolled_back", fake_mark)
    _enable(monkeypatch, _MIGRATION)

    canary = await resolve_migration(
        "claude-sonnet-3.5", "anthropic", sticky_key="user:alice", session_id="s1"
    )
    assert canary.model == "claude-sonnet-3.7"
    assert stored["s1"]["old_model"] == "claude-sonnet-3.5"
    assert get_migration_stats()["snapshots"] == 1

    await rollback_migration("m1")
    restored = await resolve_migration(
        "claude-sonnet-3.5", "anthropic", sticky_key="user:alice", session_id="s1"
    )
    assert restored.model == "claude-sonnet-3.5"
    assert restored.rolled_back and restored.from_snapshot
    assert any(span.span_type == "llm.migration.rollback" for span in get_span_buffer())


async def test_auto_rollback_on_error_rate_regression(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch, _MIGRATION)
    for _ in range(2):
        await record_outcome("m1", in_canary=False, success=True, cost_usd=0.1)
    for _ in range(2):
        await record_outcome("m1", in_canary=True, success=False, cost_usd=0.1)
    stats = get_migration_stats()
    assert stats["rollbacks"][("m1", "error_rate")] == 1
    definition = await get_migration("m1")
    assert definition is not None and definition.status == "rolled_back"
    assert definition.phase_pct == 0


async def test_auto_rollback_on_cost_regression(monkeypatch: pytest.MonkeyPatch):
    config = json.loads(json.dumps(_MIGRATION))
    config["m1"]["config"]["cost_ratio"] = 1.5
    _enable(monkeypatch, config)
    for _ in range(2):
        await record_outcome("m1", in_canary=False, success=True, cost_usd=0.1)
    for _ in range(2):
        await record_outcome("m1", in_canary=True, success=True, cost_usd=0.5)
    assert get_migration_stats()["rollbacks"][("m1", "cost")] == 1


async def test_migration_span_context_binds_and_resets_attrs(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch, _MIGRATION)
    selection = await resolve_migration("claude-sonnet-3.5", sticky_key="user:alice")
    assert peek_migration_attrs() is None
    with migration_span_context(selection):
        staged = peek_migration_attrs()
        assert staged is not None
        assert staged["llm.migration.id"] == "m1"
        assert staged["llm.migration.canary"] is True
    assert peek_migration_attrs() is None


def test_bucket_is_deterministic_pii_free():
    spec = MigrationSpec(
        migration_id="m1", old_model="a", new_model="b", sticky_salt="salt"
    )
    first = bucket_for(spec, "user:alice")
    second = bucket_for(spec, "user:alice")
    assert first == second
    assert 0.0 <= first[0] < 1.0
    assert len(first[1]) == 16
