"""Tournament statistics for Prometheus (P-23)."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_verdicts: dict[str, int] = {}
_runs = 0
_wins = 0
_replans = 0
_degrades = 0
_cost_usd = 0.0


def count_verdict(verdict: str) -> None:
    """Count one finished tournament by its final verdict (never raises)."""
    global _runs, _wins
    with _lock:
        key = str(verdict) or "fail"
        _verdicts[key] = _verdicts.get(key, 0) + 1
        _runs += 1
        if key == "pass":
            _wins += 1


def count_replan() -> None:
    """Count one bounded replan iteration inside a tournament."""
    global _replans
    with _lock:
        _replans += 1


def count_degrade() -> None:
    """Count one cost-driven degrade to a single executor."""
    global _degrades
    with _lock:
        _degrades += 1


def add_cost(usd: float) -> None:
    """Accumulate the USD spent by tournament executors and the judge."""
    global _cost_usd
    try:
        value = float(usd)
    except (TypeError, ValueError):
        return
    with _lock:
        _cost_usd += value


def get_tournament_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        executed = _runs - _degrades
        return {
            "verdicts": dict(_verdicts),
            "runs": _runs,
            "wins": _wins,
            "replans": _replans,
            "degrades": _degrades,
            "cost_usd": _cost_usd,
            "win_rate": (_wins / _runs) if _runs else 0.0,
            "win_rate_executed": (_wins / executed) if executed else 0.0,
        }


def reset_tournament_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _runs, _wins, _replans, _degrades, _cost_usd
    with _lock:
        _verdicts.clear()
        _runs = 0
        _wins = 0
        _replans = 0
        _degrades = 0
        _cost_usd = 0.0


__all__ = [
    "add_cost",
    "count_degrade",
    "count_replan",
    "count_verdict",
    "get_tournament_stats",
    "reset_tournament_stats",
]
