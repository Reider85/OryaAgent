"""Rerank policy statistics for Prometheus (P-25).

Process-local, lock-guarded counters consumed by ``/metrics``: silent skips
by reason, fallback steps by level and the decision-cache hit ratio.
"""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_skips: dict[str, int] = {}
_fallbacks: dict[str, int] = {}
_cache_hits = 0
_cache_misses = 0


def count_skip(reason: str) -> None:
    """Count one silent rerank skip (never raises)."""
    global _skips
    with _lock:
        key = str(reason) or "unknown"
        _skips[key] = _skips.get(key, 0) + 1


def count_fallback(level: str) -> None:
    """Count one fallback step by its resolved level (never raises)."""
    global _fallbacks
    with _lock:
        key = str(level) or "unknown"
        _fallbacks[key] = _fallbacks.get(key, 0) + 1


def record_cache(hit: bool) -> None:
    """Record one decision-cache lookup."""
    global _cache_hits, _cache_misses
    with _lock:
        if hit:
            _cache_hits += 1
        else:
            _cache_misses += 1


def get_rerank_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        total = _cache_hits + _cache_misses
        return {
            "skips": dict(_skips),
            "fallbacks": dict(_fallbacks),
            "cache_hits": _cache_hits,
            "cache_misses": _cache_misses,
            "cache_hit_rate": (_cache_hits / total) if total else 0.0,
        }


def reset_rerank_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _cache_hits, _cache_misses
    with _lock:
        _skips.clear()
        _fallbacks.clear()
        _cache_hits = 0
        _cache_misses = 0


__all__ = [
    "count_fallback",
    "count_skip",
    "get_rerank_stats",
    "record_cache",
    "reset_rerank_stats",
]
