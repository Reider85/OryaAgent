"""Integration tests for M-03 — real PostgreSQL (skipped when unreachable).

Start infrastructure first::

    make db-up && make db-migrate
"""

from __future__ import annotations

import asyncio
import json
import uuid

import asyncpg
import pytest

from app.core.config import get_settings
from app.db import apply_migrations, close_pool, get_asyncpg_pool
from app.db.checkpoints import close_checkpointer, get_checkpointer

APP_TABLES = (
    "sessions",
    "messages",
    "tool_calls",
    "memory_audit_log",
    "session_branches",
    "branch_turns",
    "merge_history",
    "experiments",
    "experiment_events",
    "llm_migrations",
    "llm_migration_snapshots",
)
_APPLIED = [
    "0001_init",
    "0002_session_log_encryption",
    "0003_branch_schema",
    "0004_multi_tenant_rls",
    "0005_ab_framework",
    "0006_llm_migration_framework",
    "0007_agent_modes",
]
CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)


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
    p = await get_asyncpg_pool()
    yield p
    await close_pool()
    await close_checkpointer()


async def test_migrations_apply_idempotently(pool: asyncpg.Pool):
    first = await apply_migrations()
    second = await apply_migrations()
    assert second == []
    if first:
        assert "0001_init" in first


async def test_schema_tables_and_indexes_exist(pool: asyncpg.Pool):
    await apply_migrations()
    rows = await pool.fetch(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = ANY($1)",
        list(APP_TABLES),
    )
    found = {row["table_name"] for row in rows}
    assert found == set(APP_TABLES)

    idx_rows = await pool.fetch(
        "SELECT indexname FROM pg_indexes "
        "WHERE schemaname = 'public' AND indexname = ANY($1)",
        [
            "idx_messages_session_id",
            "idx_tool_calls_session_id",
            "idx_memory_audit_log_ts",
        ],
    )
    assert len(idx_rows) == 3


async def test_crud_roundtrip_all_tables(pool: asyncpg.Pool):
    await apply_migrations()
    session_id = f"20261020-000000-{uuid.uuid4().hex[:8]}"
    try:
        await pool.execute(
            "INSERT INTO sessions (session_id, title, provider, model, working_dir, metadata) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            session_id,
            "M-03 test",
            "anthropic",
            "claude-sonnet-3.5",
            "/tmp",
            json.dumps({"source": "integration"}),
        )
        msg_row = await pool.fetchrow(
            "INSERT INTO messages (session_id, seq, role, content) "
            "VALUES ($1, 1, 'user', 'hello') RETURNING id",
            session_id,
        )
        assert msg_row is not None
        message_id = msg_row["id"]

        await pool.execute(
            "INSERT INTO tool_calls "
            "(session_id, message_id, call_id, tool_name, args, result, outcome, approved_by, duration_ms) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
            session_id,
            message_id,
            "call_1",
            "read",
            json.dumps({"path": "README.md"}),
            "# OryaAgent",
            "success",
            "user",
            12,
        )
        await pool.execute(
            "INSERT INTO memory_audit_log (actor, action, file, content_preview, reason, session_id) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            "user",
            "append",
            "LEARNED.md",
            "fact preview",
            "/learn",
            session_id,
        )

        session = await pool.fetchrow(
            "SELECT * FROM sessions WHERE session_id = $1", session_id
        )
        assert session is not None
        assert session["status"] == "active"
        assert json.loads(session["metadata"]) == {"source": "integration"}

        msg = await pool.fetchrow(
            "SELECT * FROM messages WHERE session_id = $1 AND seq = 1", session_id
        )
        assert msg is not None
        assert msg["role"] == "user"
        assert msg["content"] == "hello"

        call = await pool.fetchrow(
            "SELECT * FROM tool_calls WHERE session_id = $1", session_id
        )
        assert call is not None
        assert call["tool_name"] == "read"
        assert json.loads(call["args"]) == {"path": "README.md"}
        assert call["outcome"] == "success"

        audit = await pool.fetchrow(
            "SELECT * FROM memory_audit_log WHERE session_id = $1", session_id
        )
        assert audit is not None
        assert audit["action"] == "append"
    finally:
        await pool.execute("DELETE FROM sessions WHERE session_id = $1", session_id)
        await pool.execute(
            "DELETE FROM memory_audit_log WHERE session_id = $1", session_id
        )


async def test_session_delete_cascades_messages_and_tool_calls(pool: asyncpg.Pool):
    await apply_migrations()
    session_id = f"20261020-000000-{uuid.uuid4().hex[:8]}"
    await pool.execute("INSERT INTO sessions (session_id) VALUES ($1)", session_id)
    msg_row = await pool.fetchrow(
        "INSERT INTO messages (session_id, seq, role, content) "
        "VALUES ($1, 1, 'user', 'x') RETURNING id",
        session_id,
    )
    await pool.execute(
        "INSERT INTO tool_calls (session_id, message_id, call_id, tool_name) "
        "VALUES ($1, $2, 'c', 'read')",
        session_id,
        msg_row["id"],
    )

    await pool.execute("DELETE FROM sessions WHERE session_id = $1", session_id)

    remaining_msgs = await pool.fetchval(
        "SELECT count(*) FROM messages WHERE session_id = $1", session_id
    )
    remaining_calls = await pool.fetchval(
        "SELECT count(*) FROM tool_calls WHERE session_id = $1", session_id
    )
    assert remaining_msgs == 0
    assert remaining_calls == 0


def test_checkpointer_setup_creates_tables():
    """Runs on its own SelectorEventLoop: psycopg cannot use ProactorEventLoop."""
    import selectors
    import sys

    async def scenario() -> None:
        if not await _database_reachable():
            pytest.skip("PostgreSQL not reachable — run `make db-up` first")
        p = await get_asyncpg_pool()
        try:
            await apply_migrations()
            await get_checkpointer()
            rows = await p.fetch(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename = ANY($1)",
                list(CHECKPOINT_TABLES),
            )
            found = {row["tablename"] for row in rows}
            assert "checkpoints" in found
        finally:
            await close_checkpointer()
            await close_pool()

    if sys.platform == "win32":
        loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        try:
            loop.run_until_complete(scenario())
        finally:
            loop.close()
    else:
        asyncio.run(scenario())


async def _tables_in_schema(pool: asyncpg.Pool, schema: str) -> set[str]:
    rows = await pool.fetch(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = $1 AND table_name = ANY($2)",
        schema,
        list(APP_TABLES),
    )
    return {row["table_name"] for row in rows}


async def test_downgrade_base_and_reupgrade_roundtrip(pool: asyncpg.Pool):
    """A-11: `alembic downgrade base` + re-upgrade — ROADMAP5 §18.2 rollback.

    Runs against a throwaway schema (``options=-c search_path=...`` on the
    URL) so the suite never drops the developer database's real tables.
    pgcrypto is DB-wide, though: the downgrade drops it, so the finally
    branch restores it (the CASCADE schema drop can take it with the
    throwaway schema's objects).
    """
    from urllib.parse import quote

    from app.core.config import get_settings
    from app.db.migrate import (
        apply_migrations,
        current_revision,
        downgrade,
        sync_url,
    )

    await apply_migrations()  # public baseline: alembic_version at head

    schema = "alembic_rt_a11"
    await pool.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    base = sync_url(get_settings().database_url)
    separator = "&" if "?" in base else "?"
    rt_url = f"{base}{separator}options={quote(f'-c search_path={schema}', safe='')}"

    try:
        applied = await apply_migrations(rt_url)
        assert applied == _APPLIED
        assert await _tables_in_schema(pool, schema) == set(APP_TABLES)
        assert await current_revision(rt_url) == "0007_agent_modes"

        # P-41: existing rows get 'build'; downgrade 0006 drops constraint/column.
        await pool.execute(
            f'INSERT INTO "{schema}".sessions (session_id) VALUES ($1)',
            "legacy-before-0007",
        )
        assert (
            await pool.fetchval(
                f'SELECT agent_mode FROM "{schema}".sessions WHERE session_id = $1',
                "legacy-before-0007",
            )
            == "build"
        )
        assert (
            await pool.fetchval(
                "SELECT conname FROM pg_constraint "
                "WHERE conname = 'sessions_agent_mode_check' "
                f"AND conrelid = '\"{schema}\".sessions'::regclass"
            )
            == "sessions_agent_mode_check"
        )
        assert await downgrade("0006_llm_migration_framework", rt_url) == [
            "0007_agent_modes"
        ]
        columns = await pool.fetch(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = $1 AND table_name = 'sessions' "
            "AND column_name = 'agent_mode'",
            schema,
        )
        assert columns == []
        assert await apply_migrations(rt_url) == ["0007_agent_modes"]

        reverted = await downgrade("base", rt_url)
        assert reverted == _APPLIED
        assert await _tables_in_schema(pool, schema) == set()
        assert await current_revision(rt_url) is None

        reapplied = await apply_migrations(rt_url)
        assert reapplied == _APPLIED
        assert await _tables_in_schema(pool, schema) == set(APP_TABLES)
    finally:
        await pool.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        # pgcrypto is database-wide: the rt downgrade drops it and the CASCADE
        # schema drop can leave a partial install behind — reinstall a clean
        # copy in public for the rest of the suite (A-05).
        await pool.execute("DROP EXTENSION IF EXISTS pgcrypto CASCADE")
        await pool.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")


async def test_tenant_rls_isolates_rows(pool: asyncpg.Pool):
    """P-06: a tenant sees only its own rows; cross-tenant writes are refused.

    The CI/app role is a superuser, which bypasses RLS even with FORCE.
    Exercise the policies through a NOSUPERUSER/NOBYPASSRLS probe role so the
    assertions actually test row-level security.
    """
    await apply_migrations()
    raw = getattr(pool, "_pool", pool)
    await raw.execute(
        "DO $$ BEGIN IF NOT EXISTS "
        "(SELECT 1 FROM pg_roles WHERE rolname = 'orya_rls_probe') "
        "THEN CREATE ROLE orya_rls_probe NOLOGIN NOSUPERUSER NOBYPASSRLS; "
        "END IF; END $$;"
    )
    await raw.execute("ALTER ROLE orya_rls_probe NOLOGIN NOSUPERUSER NOBYPASSRLS")
    await raw.execute("GRANT USAGE ON SCHEMA public TO orya_rls_probe")
    await raw.execute("GRANT SELECT, INSERT, DELETE ON sessions TO orya_rls_probe")

    tenant_a = "44444444-4444-4444-4444-444444444444"
    tenant_b = "55555555-5555-5555-5555-555555555555"
    sid_a = f"rls-a-{uuid.uuid4().hex}"
    sid_b = f"rls-b-{uuid.uuid4().hex}"

    async def as_probe(tenant_id: str, sql: str, *args, fetch: bool = False):
        async with raw.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE orya_rls_probe")
                await conn.execute(
                    "SELECT set_config('app.current_tenant', $1, true)", tenant_id
                )
                if fetch:
                    return await conn.fetch(sql, *args)
                return await conn.execute(sql, *args)

    try:
        await as_probe(
            tenant_a,
            "INSERT INTO sessions (session_id, title) VALUES ($1, 'a')",
            sid_a,
        )
        await as_probe(
            tenant_b,
            "INSERT INTO sessions (session_id, title) VALUES ($1, 'b')",
            sid_b,
        )
        ids = [sid_a, sid_b]
        visible_a = await as_probe(
            tenant_a,
            "SELECT session_id FROM sessions WHERE session_id = ANY($1)",
            ids,
            fetch=True,
        )
        assert [row["session_id"] for row in visible_a] == [sid_a]
        visible_b = await as_probe(
            tenant_b,
            "SELECT session_id FROM sessions WHERE session_id = ANY($1)",
            ids,
            fetch=True,
        )
        assert [row["session_id"] for row in visible_b] == [sid_b]
        with pytest.raises(asyncpg.PostgresError):
            await as_probe(
                tenant_a,
                "INSERT INTO sessions (session_id, tenant_id) VALUES ($1, $2)",
                f"rls-bad-{uuid.uuid4().hex}",
                tenant_b,
            )
    finally:
        await as_probe(tenant_a, "DELETE FROM sessions WHERE session_id = $1", sid_a)
        await as_probe(tenant_b, "DELETE FROM sessions WHERE session_id = $1", sid_b)
