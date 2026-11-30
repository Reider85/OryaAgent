"""Chaos scenarios (P-12): shared in-process fakes (no external infra)."""

from __future__ import annotations

from typing import Any


class FakeRedis:
    """Minimal async Redis double with the methods ``CacheWrapper`` uses."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.hashes: dict[str, dict[str, int]] = {}

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = value
        return True

    async def sadd(self, key: str, *members: str) -> int:
        bucket = self.sets.setdefault(key, set())
        before = len(bucket)
        bucket.update(members)
        return len(bucket) - before

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
            self.sets.pop(key, None)
        return removed

    async def expire(self, key: str, seconds: int) -> bool:
        return key in self.store or key in self.sets

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        bucket = self.hashes.setdefault(key, {})
        bucket[field] = bucket.get(field, 0) + amount
        return bucket[field]

    async def aclose(self) -> None:
        return None


class ScriptedModel:
    """Model stand-in that replays responses/exceptions to ``ainvoke``."""

    def __init__(self, *responses: Any) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def ainvoke(self, messages: Any) -> Any:
        self.calls += 1
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakePool:
    """Opaque asyncpg pool stand-in (never opens a real connection)."""

    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True
