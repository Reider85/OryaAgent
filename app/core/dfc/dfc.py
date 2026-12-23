"""DFC: Dynamic Fast Context - 5 layers (HEAT/HOT/WARM/COLD/ICE) + BackgroundCompactor."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import redis.asyncio as redis

from app.core.observability.spans import emit_span

# Import CompactSummary from models to avoid duplication
from .models import CompactSummary

logger = logging.getLogger(__name__)


class HeatCache:
    """Predicted HOT layer with optional TTL and hit/miss accounting (P-22)."""

    def __init__(self, max_size: int = 4000, ttl_s: float | None = None):
        self.max_size = max_size
        self.ttl_s = ttl_s
        self.cache: OrderedDict[str, str] = OrderedDict()
        self._expires: dict[str, float] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> str | None:
        """Get a live value; expired entries count as misses and are dropped."""
        with self._lock:
            value = self.cache.get(key)
            if value is None:
                self.misses += 1
                return None
            deadline = self._expires.get(key)
            if deadline is not None and time.monotonic() >= deadline:
                self.cache.pop(key, None)
                self._expires.pop(key, None)
                self.misses += 1
                return None
            self.cache.move_to_end(key)
            self.hits += 1
            return value

    def put(self, key: str, value: str, *, ttl_s: float | None = None) -> None:
        """Store a value; a positive TTL overrides the cache default."""
        ttl = self.ttl_s if ttl_s is None else ttl_s
        with self._lock:
            self.cache[key] = value
            self.cache.move_to_end(key)
            if ttl and ttl > 0:
                self._expires[key] = time.monotonic() + ttl
            else:
                self._expires.pop(key, None)

            while self._get_size() > self.max_size:
                oldest_key = next(iter(self.cache))
                self.cache.pop(oldest_key)
                self._expires.pop(oldest_key, None)

    def _get_size(self) -> int:
        """Get current size in tokens (simplified)."""
        return sum(len(str(v)) for v in self.cache.values())

    def snapshot(self) -> HeatCache:
        """Copy the live cache state for an immutable DFC snapshot."""
        with self._lock:
            clone = HeatCache(max_size=self.max_size, ttl_s=self.ttl_s)
            clone.cache = OrderedDict(self.cache)
            clone._expires = dict(self._expires)
            return clone

    def get_stats(self) -> dict[str, Any]:
        """Get cache statistics (older hit_count/miss_count keys preserved)."""
        with self._lock:
            total = self.hits + self.misses
            return {
                "size": self._get_size(),
                "max_size": self.max_size,
                "hits": self.hits,
                "misses": self.misses,
                "hit_count": self.hits,
                "miss_count": self.misses,
                "hit_rate": self.hits / total if total else 0.0,
            }


class DFC:
    """Dynamic Fast Context - 5 layers: HEAT/HOT/WARM/COLD/ICE."""

    def __init__(
        self,
        ukb_router: Any = None,  # UKBRouter from B-27
        lsp_bus: Any = None,  # LSPBus from B-26
        memory: Any = None,  # SQLiteStore from B-21
        redis_client: redis.Redis = None,
        max_hot_size: int = 8000,
        max_warm_size: int = 32000,
        heat_cache_size: int = 4000,
        todos: dict[str, list[dict[str, Any]]] | None = None,
    ):
        self.ukb_router = ukb_router
        self.lsp_bus = lsp_bus
        self.memory = memory
        self.redis_client = redis_client

        # Layer sizes
        self.max_hot_size = max_hot_size
        self.max_warm_size = max_warm_size
        self.heat_cache_size = heat_cache_size

        # Layers
        self.heat = HeatCache(max_size=heat_cache_size)
        self.hot: OrderedDict[str, str] = OrderedDict()
        self.warm: OrderedDict[str, str] = OrderedDict()
        self.cold: list[CompactSummary] = []
        # P-34: per-session todo plans (deep-copied by snapshot() for
        # subagent isolation; mirrored into HOT/Redis for persistence).
        self.todos: dict[str, list[dict[str, Any]]] = {
            str(sid): [dict(item) for item in items]
            for sid, items in (todos or {}).items()
        }
        self._lock = threading.Lock()

        # Background compactor
        self.compactor = BackgroundCompactor(self)
        self.compactor_task: asyncio.Task | None = None

    async def initialize(self) -> None:
        """Initialize DFC from Redis."""
        if not self.redis_client:
            return

        try:
            # Load HOT layer
            hot_data = await self.redis_client.get(f"orya:dfc:hot:{id(self)}")
            if hot_data:
                hot_json = json.loads(hot_data)
                self.hot = OrderedDict(hot_json)

            # Load WARM layer
            warm_data = await self.redis_client.get(f"orya:dfc:warm:{id(self)}")
            if warm_data:
                warm_json = json.loads(warm_data)
                self.warm = OrderedDict(warm_json)

            # P-34: per-session todo plans
            todo_data = await self.redis_client.get(f"orya:dfc:todos:{id(self)}")
            if todo_data:
                with self._lock:
                    self.todos = {
                        str(sid): [dict(item) for item in items]
                        for sid, items in json.loads(todo_data).items()
                    }

            logger.info("DFC initialized from Redis")

        except Exception as e:
            logger.error(f"Error initializing DFC from Redis: {e}")

    async def save_to_redis(self) -> None:
        """Save DFC state to Redis."""
        if not self.redis_client:
            return

        try:
            # Save HOT layer
            await self.redis_client.set(
                f"orya:dfc:hot:{id(self)}",
                json.dumps(list(self.hot.items())),
                ex=3600,  # 1 hour TTL
            )

            # Save WARM layer
            await self.redis_client.set(
                f"orya:dfc:warm:{id(self)}",
                json.dumps(list(self.warm.items())),
                ex=3600,  # 1 hour TTL
            )

            # P-34: per-session todo plans
            with self._lock:
                todos_snapshot = {sid: list(items) for sid, items in self.todos.items()}
            await self.redis_client.set(
                f"orya:dfc:todos:{id(self)}",
                json.dumps(todos_snapshot, ensure_ascii=False),
                ex=3600,
            )

        except Exception as e:
            logger.error(f"Error saving DFC to Redis: {e}")

    def assemble_hot(self, plan: dict[str, Any]) -> str:
        """Assemble HOT context from plan and layers."""
        emit_span(
            span_type="dfc.assemble_hot",
            name="dfc.assemble_hot",
            attributes={
                "dfc.hot_size_tokens": self._get_hot_size(),
                "dfc.warm_size_tokens": self._get_warm_size(),
                "dfc.cold_size": len(self.cold),
            },
        )

        # Start with cacheable prefix (from plan)
        cacheable_prefix = plan.get("cacheable_prefix", "")

        # Add dynamic suffix from HOT layer
        dynamic_suffix = []
        for key, value in self.hot.items():
            dynamic_suffix.append(f"{key}: {value}")

        # Add prefetch hints from plan
        prefetch_hints = plan.get("prefetch_hints", [])
        if prefetch_hints:
            dynamic_suffix.append("Prefetch hints:")
            for hint in prefetch_hints:
                dynamic_suffix.append(f"- {hint}")

        # Combine everything
        hot_context = "\n".join(
            [
                cacheable_prefix,
                *dynamic_suffix,
            ]
        )

        return hot_context

    def promote_to_hot(self, key: str, value: str) -> None:
        """Promote item to HOT layer with demotion to WARM if needed."""
        with self._lock:
            self.hot[key] = value
            self.hot.move_to_end(key)

            while self._get_hot_size() > self.max_hot_size:
                oldest_key = next(iter(self.hot))
                oldest_value = self.hot.pop(oldest_key)
                self.warm[oldest_key] = oldest_value
                self.warm.move_to_end(oldest_key)

    def promote_heat(self, key: str) -> bool:
        """Move a warmed entry from HEAT into HOT; False on miss/expiry (P-22)."""
        value = self.heat.get(key)
        if value is None:
            return False
        self.promote_to_hot(key, value)
        return True

    def get_todos(self, session_id: str) -> list[dict[str, Any]]:
        """P-34: deep copy of one session's todo entries (empty when absent)."""
        with self._lock:
            return [dict(item) for item in self.todos.get(str(session_id), [])]

    def set_todos(self, session_id: str, items: list[dict[str, Any]]) -> None:
        """P-34: replace one session's todo entries; also mirror into HOT."""
        key = str(session_id)
        copied = [dict(item) for item in items]
        with self._lock:
            self.todos[key] = copied
            self.hot[f"todo:{key}"] = json.dumps(copied, ensure_ascii=False)
            self.hot.move_to_end(f"todo:{key}")

    def snapshot(self) -> DFC:
        """Create immutable snapshot of DFC state."""
        snapshot = DFC(
            ukb_router=self.ukb_router,
            lsp_bus=self.lsp_bus,
            memory=self.memory,
            redis_client=self.redis_client,
            max_hot_size=self.max_hot_size,
            max_warm_size=self.max_warm_size,
            heat_cache_size=self.heat_cache_size,
        )

        with self._lock:
            snapshot.heat = self.heat.snapshot()
            snapshot.hot = OrderedDict(self.hot)
            snapshot.warm = OrderedDict(self.warm)
            snapshot.cold = list(self.cold)
            snapshot.todos = {
                sid: [dict(item) for item in items] for sid, items in self.todos.items()
            }

        return snapshot

    def _get_hot_size(self) -> int:
        """Get HOT layer size in tokens (simplified)."""
        return sum(len(str(v)) for v in self.hot.values())

    def _get_warm_size(self) -> int:
        """Get WARM layer size in tokens (simplified)."""
        return sum(len(str(v)) for v in self.warm.values())

    async def start_background_compactor(self) -> None:
        """Start background compactor task."""
        if self.compactor_task and not self.compactor_task.done():
            return

        self.compactor_task = asyncio.create_task(self.compactor.run())

    async def stop_background_compactor(self) -> None:
        """Stop background compactor task."""
        if self.compactor_task and not self.compactor_task.done():
            self.compactor_task.cancel()
            try:
                await self.compactor_task
            except asyncio.CancelledError:
                pass


class BackgroundCompactor:
    """Background compactor for WARM→COLD transitions."""

    def __init__(self, dfc: DFC):
        self.dfc = dfc
        self.compaction_interval = 60  # 1 minute
        self.last_compaction = 0
        self.compaction_count = 0

    async def run(self) -> None:
        """Run background compaction loop."""
        while True:
            try:
                await asyncio.sleep(self.compaction_interval)
                await self.compact_if_needed()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in background compactor: {e}")

    async def compact_if_needed(self) -> None:
        """Compact WARM→COLD if needed."""
        current_time = time.time()

        # Compact after 10 turns or every minute
        if (
            current_time - self.last_compaction > 60 or len(self.dfc.warm) > 100
        ):  # Or some other trigger
            await self.compact_warm_to_cold()
            self.last_compaction = current_time
            self.compaction_count += 1

    async def compact_warm_to_cold(self) -> None:
        """Compact oldest items from WARM to COLD."""
        # Take oldest 20% of WARM items
        warm_before = len(self.dfc.warm)
        cold_before = len(self.dfc.cold)
        items_to_compact = max(1, len(self.dfc.warm) // 5)
        items = list(self.dfc.warm.items())[:items_to_compact]

        # Create summaries
        for key, value in items:
            content_hash = hashlib.sha256((key + value).encode()).hexdigest()
            summary = f"Summary of {key}: {value[:100]}..."  # Simplified summary

            compact_summary = CompactSummary(
                content_hash=content_hash,
                summary=summary,
                metadata={"original_key": key, "original_value": value},
            )

            self.dfc.cold.append(compact_summary)

            # Remove from WARM
            if key in self.dfc.warm:
                self.dfc.warm.pop(key)

        # Emit the span after the pass with before/after sizes (emit_span
        # is a plain emitter, not an object with set_attribute).
        emit_span(
            span_type="dfc.compact",
            name="dfc.compact",
            attributes={
                "dfc.warm_size_before": warm_before,
                "dfc.cold_size_before": cold_before,
                "dfc.warm_size_after": len(self.dfc.warm),
                "dfc.cold_size_after": len(self.dfc.cold),
                "dfc.compacted_items": items_to_compact,
            },
        )

        logger.info(f"Compacted {items_to_compact} items from WARM to COLD")


# Global DFC instance
_dfc_instance: DFC | None = None

# P-34: active DFC view for the current task. Subagents bind an immutable
# ``dfc.snapshot()`` here so their writes never reach the parent DFC.
_active_dfc: ContextVar[DFC | None] = ContextVar("orya_active_dfc", default=None)


@contextmanager
def dfc_scope(dfc: DFC | None) -> Iterator[None]:
    """Bind ``dfc`` as the active DFC view for this task (restores on exit)."""
    token = _active_dfc.set(dfc)
    try:
        yield
    finally:
        _active_dfc.reset(token)


def active_dfc() -> DFC | None:
    """Return the task-local DFC view, or ``None`` when none is bound."""
    return _active_dfc.get()


def get_dfc() -> DFC:
    """Get global DFC instance."""
    if _dfc_instance is None:
        raise RuntimeError("DFC not initialized")
    return _dfc_instance


def ensure_dfc() -> DFC:
    """Return the task-local DFC view or lazily initialize the global one.

    P-34 tools run both in the FastAPI lifespan (DFC initialized) and in
    unit tests / direct graph invocations (no lifespan); lazy init keeps both
    paths working without raising ``RuntimeError``.
    """
    scoped = _active_dfc.get()
    if scoped is not None:
        return scoped
    return initialize_dfc()


def initialize_dfc(
    ukb_router: Any = None,
    lsp_bus: Any = None,
    memory: Any = None,
    redis_client: redis.Redis = None,
) -> DFC:
    """Initialize global DFC instance."""
    global _dfc_instance

    if _dfc_instance is None:
        _dfc_instance = DFC(
            ukb_router=ukb_router,
            lsp_bus=lsp_bus,
            memory=memory,
            redis_client=redis_client,
        )

    return _dfc_instance
