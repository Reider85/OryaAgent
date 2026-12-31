"""Experiment persistence (P-07).

Asyncpg helpers for the ``experiments`` / ``experiment_events`` tables. All
queries go through :func:`app.db.get_asyncpg_pool`, so tenant GUCs are applied
by the P-06 ``TenantPool`` adapter automatically. Failures are surfaced to
:mod:`app.core.experiments`, which degrades to the in-memory fallback — the
agent loop must never fail because the experiment database is down.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import asyncpg

from app.db import get_asyncpg_pool

_DAILY_METRICS_SQL = """
SELECT variant, day::text AS day,
       COUNT(*)::int AS sessions,
       COUNT(*) FILTER (WHERE success IS TRUE)::int AS successes,
       COALESCE(AVG(cost_usd), 0)::float8 AS avg_cost_usd,
       COALESCE(AVG(steps), 0)::float8 AS avg_steps,
       AVG(satisfaction)::float8 AS avg_satisfaction,
       COUNT(satisfaction)::int AS feedback_count
FROM experiment_events
WHERE experiment_id = $1 AND day >= CURRENT_DATE - $2::int
GROUP BY variant, day
ORDER BY day, variant
"""


def _json(value: Any) -> str:
    return json.dumps(value if value is not None else {})


def _experiment_row(row: asyncpg.Record | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    for key in ("created_at", "updated_at"):
        if data.get(key) is not None:
            data[key] = data[key].isoformat()
    for key in ("variants", "sequential_config"):
        value = data.get(key)
        if isinstance(value, str):
            try:
                data[key] = json.loads(value)
            except (TypeError, ValueError):
                data[key] = {}
    return data


async def upsert_experiment(
    experiment_id: str,
    *,
    name: str = "",
    description: str = "",
    enabled: bool = True,
    sticky_salt: str = "",
    variants: list[dict] | None = None,
    sequential_config: dict | None = None,
    pool: asyncpg.Pool | None = None,
) -> dict:
    """Insert or replace one experiment definition (admin UI write path)."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "INSERT INTO experiments (experiment_id, name, description, enabled, "
        "sticky_salt, variants, sequential_config) "
        "VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb) "
        "ON CONFLICT (experiment_id) DO UPDATE SET "
        "name = EXCLUDED.name, description = EXCLUDED.description, "
        "enabled = EXCLUDED.enabled, sticky_salt = EXCLUDED.sticky_salt, "
        "variants = EXCLUDED.variants, sequential_config = EXCLUDED.sequential_config, "
        "updated_at = now() RETURNING *",
        experiment_id,
        name,
        description,
        enabled,
        sticky_salt,
        _json(variants or []),
        _json(sequential_config or {}),
    )
    result = _experiment_row(row)
    if result is None:  # pragma: no cover - INSERT..RETURNING always returns a row
        raise RuntimeError(f"failed to upsert experiment {experiment_id!r}")
    return result


async def get_experiment(
    experiment_id: str, *, pool: asyncpg.Pool | None = None
) -> dict | None:
    """Return one experiment definition, or ``None`` when unknown."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "SELECT * FROM experiments WHERE experiment_id = $1", experiment_id
    )
    return _experiment_row(row)


async def list_experiments(*, pool: asyncpg.Pool | None = None) -> list[dict]:
    """Return all experiment definitions (newest update first)."""
    if pool is None:
        pool = await get_asyncpg_pool()
    rows = await pool.fetch(
        "SELECT * FROM experiments ORDER BY updated_at DESC, experiment_id"
    )
    return [value for row in rows if (value := _experiment_row(row)) is not None]


async def insert_event(
    *,
    session_id: str,
    experiment_id: str,
    variant: str,
    sticky_key_hash: str = "",
    day: date | str | None = None,
    success: bool | None = None,
    cost_usd: float = 0.0,
    steps: int = 0,
    satisfaction: int | None = None,
    pool: asyncpg.Pool | None = None,
) -> dict:
    """Write the outcome of one turn for later daily aggregation."""
    if pool is None:
        pool = await get_asyncpg_pool()
    day_value: date | None
    if isinstance(day, str):
        day_value = date.fromisoformat(day)
    else:
        day_value = day
    row = await pool.fetchrow(
        "INSERT INTO experiment_events (session_id, experiment_id, variant, "
        "sticky_key_hash, day, success, cost_usd, steps, satisfaction) "
        "VALUES ($1, $2, $3, $4, COALESCE($5::date, CURRENT_DATE), "
        "$6, $7, $8, $9) RETURNING *",
        session_id,
        experiment_id,
        variant,
        sticky_key_hash,
        day_value,
        success,
        cost_usd,
        steps,
        satisfaction,
    )
    return dict(row) if row is not None else {}


async def set_feedback(
    session_id: str, satisfaction: int, *, pool: asyncpg.Pool | None = None
) -> dict | None:
    """Stamp the latest event of a session with a thumbs rating (-1 / +1)."""
    if pool is None:
        pool = await get_asyncpg_pool()
    row = await pool.fetchrow(
        "UPDATE experiment_events SET satisfaction = $2 WHERE id = ("
        "SELECT id FROM experiment_events WHERE session_id = $1 "
        "ORDER BY created_at DESC, id DESC LIMIT 1) "
        "RETURNING experiment_id, variant, satisfaction",
        session_id,
        satisfaction,
    )
    return dict(row) if row is not None else None


async def daily_metrics(
    experiment_id: str, *, days: int = 7, pool: asyncpg.Pool | None = None
) -> list[dict]:
    """Aggregate per-variant daily metrics for the last ``days`` calendar days."""
    if pool is None:
        pool = await get_asyncpg_pool()
    rows = await pool.fetch(_DAILY_METRICS_SQL, experiment_id, max(1, int(days)))
    return [dict(row) for row in rows]
