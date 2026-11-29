"""Integration tests for P-10 — LLM migration persistence on real PostgreSQL.

Skipped unless ``make db-up && make db-migrate`` has been run (same probe as
``tests/integration/test_experiments_postgres.py``).
"""

from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from app.core.config import get_settings
from app.core.tenants import with_current_tenant
from app.db import apply_migrations, close_pool, get_asyncpg_pool
from app.db.llm_migration import (
    get_migration,
    get_snapshot,
    insert_snapshot,
    list_migrations,
    mark_rolled_back,
    set_phase,
    upsert_migration,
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


async def test_migration_and_snapshot_roundtrip(pool: asyncpg.Pool):
    migration_id = f"mig_{uuid.uuid4().hex[:8]}"
    session_id = f"s_{uuid.uuid4().hex[:8]}"
    with with_current_tenant(None):
        definition = await upsert_migration(
            migration_id,
            old_model="claude-sonnet-3.5",
            new_model="claude-sonnet-3.7",
            old_provider="anthropic",
            new_provider="anthropic",
            sticky_salt="salt",
            config={"min_samples": 2},
            pool=pool,
        )
        assert definition["migration_id"] == migration_id
        assert definition["status"] == "prepared"
        assert definition["config"]["min_samples"] == 2
        assert (await get_migration(migration_id, pool=pool))["new_model"] == (
            "claude-sonnet-3.7"
        )
        assert migration_id in {
            item["migration_id"] for item in await list_migrations(pool=pool)
        }

        await create_session(session_id=session_id, pool=pool)
        snapshot = await insert_snapshot(
            migration_id,
            session_id,
            old_model="claude-sonnet-3.5",
            old_provider="anthropic",
            prompt_version="v2",
            assignment={"variant": "a"},
            pool=pool,
        )
        assert snapshot is not None and snapshot["in_canary"] is True
        restored = await get_snapshot(migration_id, session_id, pool=pool)
        assert restored is not None
        assert restored["old_model"] == "claude-sonnet-3.5"
        assert restored["assignment"] == {"variant": "a"}

        ramped = await set_phase(migration_id, 25, status="active", pool=pool)
        assert ramped is not None and ramped["phase_pct"] == 25
        rolled_back = await mark_rolled_back(migration_id, pool=pool)
        assert rolled_back is not None and rolled_back["status"] == "rolled_back"
        assert rolled_back["phase_pct"] == 0
