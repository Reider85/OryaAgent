"""Integration tests for P-07 — experiment persistence on real PostgreSQL.

Skipped unless ``make db-up && make db-migrate`` has been run (same probe as
``tests/integration/test_db_postgres.py``).
"""

from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from app.core.config import get_settings
from app.core.tenants import with_current_tenant
from app.db import apply_migrations, close_pool, get_asyncpg_pool
from app.db.experiments import (
    daily_metrics,
    get_experiment,
    insert_event,
    list_experiments,
    set_feedback,
    upsert_experiment,
)
from app.db.session_log import create_session


async def _database_reachable() -> bool:
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(get_settings().database_url), timeout=2.0
        )
    except (OSError, TimeoutError, asyncpg.PostgresError):
        return False
    await conn.close()
    return True


@pytest.fixture
async def pool():
    if not await _database_reachable():
        pytest.skip("PostgreSQL not reachable — run `make db-up` first")
    await apply_migrations()
    p = await get_asyncpg_pool()
    yield p
    await close_pool()


async def test_experiment_roundtrip_and_daily_metrics(pool: asyncpg.Pool):
    experiment_id = f"exp_{uuid.uuid4().hex[:8]}"
    session_id = f"s_{uuid.uuid4().hex[:8]}"
    with with_current_tenant(None):
        definition = await upsert_experiment(
            experiment_id,
            name="Checkout",
            sticky_salt="salty",
            variants=[{"name": "a", "weight": 1}, {"name": "b", "weight": 1}],
            sequential_config={"alpha": 0.05, "min_samples": 2},
            pool=pool,
        )
        assert definition["experiment_id"] == experiment_id
        assert (await get_experiment(experiment_id, pool=pool))["name"] == "Checkout"
        assert experiment_id in {
            item["experiment_id"] for item in await list_experiments(pool=pool)
        }

        session = await create_session(
            session_id=session_id,
            experiment_id=experiment_id,
            experiment_variant="a",
            pool=pool,
        )
        assert session["experiment_id"] == experiment_id
        assert session["experiment_variant"] == "a"

        await insert_event(
            session_id=session_id,
            experiment_id=experiment_id,
            variant="a",
            success=True,
            cost_usd=0.01,
            steps=2,
            pool=pool,
        )
        await set_feedback(session_id, 1, pool=pool)
        rows = await daily_metrics(experiment_id, days=1, pool=pool)
        assert len(rows) == 1
        assert rows[0]["variant"] == "a"
        assert rows[0]["sessions"] == 1
        assert rows[0]["successes"] == 1
        assert rows[0]["feedback_count"] == 1
