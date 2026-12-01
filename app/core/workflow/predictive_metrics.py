"""Predictive planner statistics for Prometheus (P-22)."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_hits = 0
_misses = 0
_turns = 0
_warms = 0
_promotions = 0
_dpo_updates = 0
_errors = 0


def count_turn() -> None:
    """Count one observed user turn (never raises)."""
    global _turns
    with _lock:
        _turns += 1


def count_hit() -> None:
    """Count one prediction that matched the following actual prompt."""
    global _hits
    with _lock:
        _hits += 1


def count_miss() -> None:
    """Count one prediction miss or failed prediction tick."""
    global _misses
    with _lock:
        _misses += 1


def count_warm(count: int = 1) -> None:
    """Count entries written into Heat Cache."""
    global _warms
    with _lock:
        _warms += max(0, int(count))


def count_promotion() -> None:
    """Count one warmed entry promoted from Heat Cache into HOT."""
    global _promotions
    with _lock:
        _promotions += 1


def count_dpo_update() -> None:
    """Count one in-process DPO weight update."""
    global _dpo_updates
    with _lock:
        _dpo_updates += 1


def count_error() -> None:
    """Count one swallowed background tick error."""
    global _errors
    with _lock:
        _errors += 1


def get_predictive_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        total = _hits + _misses
        return {
            "turns": _turns,
            "hits": _hits,
            "misses": _misses,
            "miss_total": _misses,
            "accuracy": (_hits / total) if total else 0.0,
            "warms": _warms,
            "promotions": _promotions,
            "dpo_updates": _dpo_updates,
            "errors": _errors,
        }


def reset_predictive_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _hits, _misses, _turns, _warms, _promotions, _dpo_updates, _errors
    with _lock:
        _hits = 0
        _misses = 0
        _turns = 0
        _warms = 0
        _promotions = 0
        _dpo_updates = 0
        _errors = 0
