"""Rerank policy with skip + fallback chain (P-25).

OriaHS cross-encoder rerank is ~100 ms and is wasted on identifier lookups
and very short queries. This module decides per query whether to rerank,
reuse a cached decision or degrade through ``hybrid+rerank → hybrid →
lexical → degraded``. Degradation is silent for the user: an empty result
plus a warning and ``retrieval.fallback`` spans, never an exception.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from app.core.config import get_settings
from app.core.observability.spans import emit_span
from app.core.retrieval.models import (
    LexicalSearchUnavailableError,
    RerankDecision,
    RerankUnavailableError,
    RetrievedChunk,
    VectorStoreUnavailableError,
)
from app.core.retrieval.rerank_metrics import (
    count_fallback,
    count_skip,
    get_rerank_stats,
    record_cache,
)

if TYPE_CHECKING:
    from app.core.ukb.router import UKBRouter

logger = logging.getLogger(__name__)

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_IDENTIFIER_TOP_K = 5
_UNAVAILABLE = (
    RerankUnavailableError,
    VectorStoreUnavailableError,
    LexicalSearchUnavailableError,
)


class RerankPolicy:
    """Policy-driven rerank skip + fallback chain (P-25)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, tuple[RerankDecision, float]] = OrderedDict()
        self._generation = 0

    def decide(self, query: str, state: dict[str, Any] | None = None) -> RerankDecision:
        """Decide whether to rerank ``query`` (never raises)."""
        settings = get_settings()
        text = str(query or "").strip()
        if not settings.rerank_policy_enabled:
            return RerankDecision(
                apply_rerank=True,
                top_k_pre=settings.rerank_top_k_pre,
                top_k_post=settings.rerank_top_k_post,
                reason="disabled",
            )

        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        cached = self._lookup(key)
        record_cache(cached is not None)
        if cached is not None:
            decision = RerankDecision(
                apply_rerank=cached.apply_rerank,
                from_cache=True,
                top_k_pre=cached.top_k_pre,
                top_k_post=cached.top_k_post,
                reason="from_cache",
            )
            self._emit(decision, text)
            return decision

        if _IDENTIFIER_RE.match(text):
            decision = RerankDecision(
                apply_rerank=False,
                top_k_pre=_IDENTIFIER_TOP_K,
                top_k_post=_IDENTIFIER_TOP_K,
                reason="identifier_lookup",
            )
        elif len(text.split()) < settings.rerank_short_query_max_words:
            decision = RerankDecision(
                apply_rerank=False,
                top_k_pre=settings.rerank_short_query_max_words,
                top_k_post=settings.rerank_short_query_max_words,
                reason="short_query",
            )
        else:
            decision = RerankDecision(
                apply_rerank=True,
                top_k_pre=settings.rerank_top_k_pre,
                top_k_post=settings.rerank_top_k_post,
                reason="default",
            )

        if decision.reason in ("identifier_lookup", "short_query"):
            count_skip(decision.reason)
        self._store(key, decision, settings.rerank_cache_ttl_seconds)
        self._emit(decision, text)
        return decision

    async def execute_with_fallback(
        self,
        query: str,
        ukb: UKBRouter,
        *,
        top_k: int | None = None,
        state: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """Run the fallback chain and return chunks (degraded = empty)."""
        decision = self.decide(query, state)
        effective_top_k = top_k or decision.top_k_post
        filters = (state or {}).get("filters")
        session_id = (state or {}).get("session_id")

        attempts: list[tuple[str, Callable[[], Awaitable[list[RetrievedChunk]]]]] = []
        if decision.apply_rerank:
            attempts.append(
                (
                    "hybrid+rerank",
                    lambda: ukb.hybrid_search(
                        query, rerank=True, top_k=decision.top_k_pre, filters=filters
                    ),
                )
            )
        attempts.append(
            (
                "hybrid",
                lambda: ukb.hybrid_search(
                    query, rerank=False, top_k=effective_top_k, filters=filters
                ),
            )
        )
        attempts.append(
            (
                "lexical",
                lambda: ukb.lexical_search(
                    query, top_k=effective_top_k, session_id=session_id
                ),
            )
        )

        for index, (level, attempt) in enumerate(attempts):
            started = time.time()
            try:
                results = await attempt()
            except _UNAVAILABLE as exc:
                self._fallback_span(level, "degraded", started, type(exc).__name__)
                logger.warning("retrieval level %s unavailable (%s)", level, exc)
                continue
            except Exception as exc:  # noqa: BLE001 - degradation must not raise
                self._fallback_span(level, "degraded", started, type(exc).__name__)
                logger.warning("retrieval level %s failed (%s)", level, exc)
                continue

            if results:
                if index > 0:
                    count_fallback(level)
                    self._fallback_span(level, "ok", started)
                if level == "hybrid+rerank":
                    return list(results[: decision.top_k_post])
                return list(results[:effective_top_k])
            if index > 0:
                self._fallback_span(level, "degraded", started, "empty_result")

        count_fallback("degraded")
        self._fallback_span("degraded", "degraded", time.time())
        logger.warning("all retrieval levels failed for %r; degrading to empty", query)
        return []

    def invalidate(self) -> None:
        """Drop every cached decision (memory updates, P-25)."""
        with self._lock:
            self._generation += 1
            self._cache.clear()

    def clear(self) -> None:
        """Alias for :meth:`invalidate`."""
        self.invalidate()

    def get_stats(self) -> dict[str, Any]:
        """Cache + metric counters for health/debugging."""
        with self._lock:
            size = len(self._cache)
            generation = self._generation
        stats = get_rerank_stats()
        return {
            "size": size,
            "generation": generation,
            "cache_hits": stats["cache_hits"],
            "cache_misses": stats["cache_misses"],
            "cache_hit_rate": stats["cache_hit_rate"],
        }

    def _lookup(self, key: str) -> RerankDecision | None:
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            decision, expires_at = entry
            if time.monotonic() >= expires_at:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return decision

    def _store(self, key: str, decision: RerankDecision, ttl_seconds: float) -> None:
        with self._lock:
            max_entries = get_settings().rerank_cache_max_entries
            self._cache[key] = (decision, time.monotonic() + ttl_seconds)
            self._cache.move_to_end(key)
            while len(self._cache) > max_entries:
                self._cache.popitem(last=False)

    def _emit(self, decision: RerankDecision, query: str) -> None:
        emit_span(
            span_type="retrieval.rerank",
            name=f"retrieval.rerank:{decision.reason}",
            attributes={
                "retrieval.rerank_applied": "true"
                if decision.apply_rerank
                else "false",
                "retrieval.rerank_cache_hit": "true"
                if decision.from_cache
                else "false",
                "retrieval.rerank_reason": decision.reason,
                "retrieval.query_sha256": hashlib.sha256(
                    query.encode("utf-8")
                ).hexdigest(),
            },
            status="ok",
        )

    @staticmethod
    def _fallback_span(level: str, status: str, start: float, error: str = "") -> None:
        attributes: dict[str, Any] = {"retrieval.fallback_level": level}
        if error:
            attributes["retrieval.fallback_error"] = error
        emit_span(
            span_type="retrieval.fallback",
            name=f"retrieval.fallback:{level}",
            attributes=attributes,
            status=status,
            start_time=start,
        )


_policy: RerankPolicy | None = None
_policy_lock = threading.Lock()


def get_rerank_policy() -> RerankPolicy:
    """Return the process-wide rerank policy (created lazily)."""
    global _policy
    if _policy is None:
        with _policy_lock:
            if _policy is None:
                _policy = RerankPolicy()
    return _policy


def set_rerank_policy(policy: RerankPolicy | None) -> RerankPolicy | None:
    """Replace the cached policy (tests / reconfiguration)."""
    global _policy
    with _policy_lock:
        previous, _policy = _policy, policy
    return previous


__all__ = [
    "RerankPolicy",
    "get_rerank_policy",
    "set_rerank_policy",
]
