"""Unit tests for P-06 — tenant context and the pool GUC seam (no Postgres)."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from app.core.tenants import (
    DEFAULT_TENANT_ID,
    effective_tenant,
    get_current_tenant,
    set_current_tenant,
    with_current_tenant,
)
from app.db.rls import TenantPool, wrap_pool

_TENANT = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def _reset_tenant():
    set_current_tenant(None)
    yield
    set_current_tenant(None)


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Connection:
    def __init__(self, calls: list) -> None:
        self.calls = calls

    def transaction(self) -> _Transaction:
        return _Transaction()

    async def execute(self, sql: str, *args) -> str:
        self.calls.append((sql, args))
        return "OK"

    async def fetch(self, sql: str, *args) -> list:
        self.calls.append((sql, args))
        return []

    async def fetchrow(self, sql: str, *args) -> None:
        self.calls.append((sql, args))
        return None

    async def fetchval(self, sql: str, *args) -> None:
        self.calls.append((sql, args))
        return None


class _Pool:
    def __init__(self) -> None:
        self.calls: list = []
        self.conn = _Connection(self.calls)
        self.acquire_kwargs: dict = {}

    @asynccontextmanager
    async def acquire(self, **kwargs):
        self.acquire_kwargs = kwargs
        yield self.conn

    async def close(self) -> None:
        self.closed = True


def test_tenant_context_defaults_and_restores():
    assert get_current_tenant() is None
    assert effective_tenant() == DEFAULT_TENANT_ID
    with with_current_tenant(_TENANT):
        assert get_current_tenant() == _TENANT
        assert effective_tenant() == _TENANT
    assert get_current_tenant() is None


def test_explicit_empty_tenant_is_fail_closed():
    with with_current_tenant(""):
        assert effective_tenant() == ""


async def test_pool_sets_tenant_guc_on_every_checkout():
    raw = _Pool()
    pool = wrap_pool(raw)
    assert isinstance(pool, TenantPool)
    with with_current_tenant(_TENANT):
        await pool.execute("SELECT 1", 7)
        await pool.fetch("SELECT 2")
        await pool.fetchrow("SELECT 3")
        await pool.fetchval("SELECT 4")
    assert raw.calls[0] == (
        "SELECT set_config('app.current_tenant', $1, true)",
        (_TENANT,),
    )
    assert [call[0] for call in raw.calls].count(
        "SELECT set_config('app.current_tenant', $1, true)"
    ) == 4


async def test_pool_uses_default_tenant_without_binding():
    raw = _Pool()
    await wrap_pool(raw).execute("SELECT 1")
    assert raw.calls[0][1] == (DEFAULT_TENANT_ID,)


async def test_pool_acquire_timeout_is_forwarded():
    raw = _Pool()
    pool = wrap_pool(raw)
    async with pool.acquire(timeout=3.0) as conn:
        await conn.execute("SELECT 1")
    assert raw.acquire_kwargs == {"timeout": 3.0}


def test_wrap_pool_is_idempotent_and_handles_none():
    assert wrap_pool(None) is None
    pool = TenantPool(_Pool())
    assert wrap_pool(pool) is pool
