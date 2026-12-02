"""Best-of-N statistics for Prometheus (P-26)."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_verdicts: dict[str, int] = {}
_runs = 0
_wins = 0
_tie_breaks = 0
_cost_usd = 0.0


def count_verdict(verdict: str) -> None:
    """Count one finished Best-of-N run by its final verdict (never raises)."""
    global _runs, _wins
    with _lock:
        key = str(verdict) or "fail"
        _verdicts[key] = _verdicts.get(key, 0) + 1
        _runs += 1
        if key == "pass":
            _wins += 1


def count_tie_break() -> None:
    """Count one deterministic tie resolved in favour of ``models[0]``."""
    global _tie_breaks
    with _lock:
        _tie_breaks += 1


def add_cost(usd: float) -> None:
    """Accumulate the USD spent by Best-of-N executors."""
    global _cost_usd
    try:
        value = float(usd)
    except (TypeError, ValueError):
        return
    with _lock:
        _cost_usd += value


def get_best_of_n_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        return {
            "verdicts": dict(_verdicts),
            "runs": _runs,
            "wins": _wins,
            "tie_breaks": _tie_breaks,
            "cost_usd": _cost_usd,
            "win_rate": (_wins / _runs) if _runs else 0.0,
        }


def reset_best_of_n_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _runs, _wins, _tie_breaks, _cost_usd
    with _lock:
        _verdicts.clear()
        _runs = 0
        _wins = 0
        _tie_breaks = 0
        _cost_usd = 0.0


__all__ = [
    "add_cost",
    "count_tie_break",
    "count_verdict",
    "get_best_of_n_stats",
    "reset_best_of_n_stats",
]
