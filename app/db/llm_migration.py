"""LLM migration persistence (P-10).

Asyncpg helpers for the tenant-isolated ``llm_migrations`` and
``llm_migration_snapshots`` tables. All queries go through
:func:`app.db.get_asyncpg_pool` so the P-06 ``TenantPool`` adapter applies the
tenant GUC automatically. Failures are handled by :mod:`app.core.llm_migration`,
which degrades to in-memory state — a missing database never breaks a turn.
"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from app.db import get_asyncpg_pool


def _json(value: Any) -> str:
    return json.dumps(value if value is not None else {})


def _migration_row(row: asyncpg.Record | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    for key in ("created_at", "updated_at", "rolled_back_at"):
        if data.get(key) is not None:
            data[key] = data[key].isoformat()
    value = data.get("config")
    if isinstance(value, str):
        try:
            data["config"] = json.loads(value)
        except (TypeError, ValueError):
            data["config"] = {}
    return data


def _snapshot_row(row: asyncpg.Record | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    if data.get("created_at") is not None:
        data["created_at"] = data["created_at"].isoformat()
    value = data.get("assignment")
    if isinstance(value, str):
        try:
            data["assignment"] = json.loads(value)
        except (TypeError, ValueError):
            data["assignment"] = {}
    return data


async def upsert_migration(
    migration_id: str,
    *,
    old_model: str,
    new_model: str,
    old_provider: str | None = None,
    new_provider: str | None = None,
    status: str = "prepared",
    phase_pct: int = 0,
    sticky_salt: str = "",
    config: dict | None = None,
    pool: asyncpg.Pool | None = None,
) -> dict:
    """Insert or replace one rollout definition (admin write path)."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "INSERT INTO llm_migrations (migration_id, old_model, new_model, "
        "old_provider, new_provider, status, phase_pct, sticky_salt, config) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb) "
        "ON CONFLICT (migration_id) DO UPDATE SET "
        "old_model = EXCLUDED.old_model, new_model = EXCLUDED.new_model, "
        "old_provider = EXCLUDED.old_provider, new_provider = EXCLUDED.new_provider, "
        "status = EXCLUDED.status, phase_pct = EXCLUDED.phase_pct, "
        "sticky_salt = EXCLUDED.sticky_salt, config = EXCLUDED.config, "
        "updated_at = now() RETURNING *",
        migration_id,
        old_model,
        new_model,
        old_provider,
        new_provider,
        status,
        phase_pct,
        sticky_salt,
        _json(config or {}),
    )
    result = _migration_row(row)
    if result is None:  # pragma: no cover - INSERT..RETURNING always returns a row
        raise RuntimeError(f"failed to upsert migration {migration_id!r}")
    return result


async def get_migration(
    migration_id: str, *, pool: asyncpg.Pool | None = None
) -> dict | None:
    """Return one rollout definition, or ``None`` when unknown."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "SELECT * FROM llm_migrations WHERE migration_id = $1", migration_id
    )
    return _migration_row(row)


async def list_migrations(*, pool: asyncpg.Pool | None = None) -> list[dict]:
    """Return all rollout definitions (newest update first)."""
    if pool is None:
        pool = await get_asyncpg_pool()
    rows = await pool.fetch(
        "SELECT * FROM llm_migrations ORDER BY updated_at DESC, migration_id"
    )
    return [value for row in rows if (value := _migration_row(row)) is not None]


async def set_phase(
    migration_id: str,
    phase_pct: int,
    *,
    status: str | None = None,
    pool: asyncpg.Pool | None = None,
) -> dict | None:
    """Advance (or reset) the canary ramp of one rollout."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "UPDATE llm_migrations SET phase_pct = $2, "
        "status = COALESCE($3, status), updated_at = now() "
        "WHERE migration_id = $1 RETURNING *",
        migration_id,
        phase_pct,
        status,
    )
    return _migration_row(row)


async def mark_rolled_back(
    migration_id: str, *, pool: asyncpg.Pool | None = None
) -> dict | None:
    """Stop all canary traffic and remember when the rollback happened."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "UPDATE llm_migrations SET status = 'rolled_back', phase_pct = 0, "
        "rolled_back_at = now(), updated_at = now() "
        "WHERE migration_id = $1 RETURNING *",
        migration_id,
    )
    return _migration_row(row)


async def insert_snapshot(
    migration_id: str,
    session_id: str,
    *,
    old_model: str,
    old_provider: str | None = None,
    prompt_version: str | None = None,
    assignment: dict | None = None,
    in_canary: bool = True,
    pool: asyncpg.Pool | None = None,
) -> dict | None:
    """Capture the pre-switch model of one session (idempotent per migration)."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "INSERT INTO llm_migration_snapshots (migration_id, session_id, old_model, "
        "old_provider, prompt_version, assignment, in_canary) "
        "VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7) "
        "ON CONFLICT (migration_id, session_id) DO NOTHING RETURNING *",
        migration_id,
        session_id,
        old_model,
        old_provider,
        prompt_version,
        _json(assignment or {}),
        in_canary,
    )
    return _snapshot_row(row)


async def get_snapshot(
    migration_id: str, session_id: str, *, pool: asyncpg.Pool | None = None
) -> dict | None:
    """Return the stored pre-switch snapshot for one session, if any."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "SELECT * FROM llm_migration_snapshots "
        "WHERE migration_id = $1 AND session_id = $2",
        migration_id,
        session_id,
    )
    return _snapshot_row(row)
