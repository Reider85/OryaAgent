"""Database tenant isolation seam (P-06).

The asyncpg pool hands out arbitrary connections, so a session-level
``SET app.current_tenant`` would leak across requests. :class:`TenantPool`
acquires a connection, opens a transaction and applies
``set_config('app.current_tenant', ..., true)`` — a ``SET LOCAL`` that is
automatically reverted when the transaction ends.

The tenant ContextVar lives in :mod:`app.core.tenants` so the LLM/rate-limit
layers can read it without depending on the DB package. The LangGraph
checkpointer uses a separate psycopg pool and library-owned tables; it is
intentionally outside this seam (see app/db/checkpoints.py).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg

from app.core.tenants import effective_tenant

_SET_TENANT_SQL = "SELECT set_config('app.current_tenant', $1, true)"


class TenantPool:
    """asyncpg pool adapter that pins the tenant GUC to each checkout."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def acquire(
        self, *, timeout: float | None = None
    ) -> AsyncIterator[asyncpg.Connection]:
        kwargs = {} if timeout is None else {"timeout": timeout}
        async with self._pool.acquire(**kwargs) as conn:
            async with conn.transaction():
                await conn.execute(_SET_TENANT_SQL, effective_tenant())
                yield conn

    async def execute(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> str:
        async with self.acquire(timeout=timeout) as conn:
            return await conn.execute(query, *args)

    async def fetch(self, query: str, *args: Any, timeout: float | None = None) -> list:
        async with self.acquire(timeout=timeout) as conn:
            return await conn.fetch(query, *args)

    async def fetchrow(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> asyncpg.Record | None:
        async with self.acquire(timeout=timeout) as conn:
            return await conn.fetchrow(query, *args)

    async def fetchval(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> Any:
        async with self.acquire(timeout=timeout) as conn:
            return await conn.fetchval(query, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pool, name)


def wrap_pool(pool: asyncpg.Pool | TenantPool | None) -> TenantPool | None:
    """Return the RLS-aware view of a pool (never wraps twice)."""
    if pool is None or isinstance(pool, TenantPool):
        return pool
    return TenantPool(pool)
