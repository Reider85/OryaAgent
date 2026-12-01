"""Tri-model statistics for Prometheus (B-25)."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_verdicts: dict[str, int] = {"pass": 0, "fail": 0, "replan": 0}
_replans = 0
_turns = 0


def count_verdict(verdict: str) -> None:
    """Count a final verdict or a scheduled replan (never raises)."""
    key = verdict if verdict in _verdicts else "fail"
    with _lock:
        _verdicts[key] += 1


def count_replan() -> None:
    """Count one replan execution."""
    global _replans
    with _lock:
        _replans += 1


def count_turn() -> None:
    """Count one completed tri-model turn."""
    global _turns
    with _lock:
        _turns += 1


def get_tri_model_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        return {
            "verdicts": dict(_verdicts),
            "replans": _replans,
            "turns": _turns,
        }


def reset_tri_model_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _replans, _turns
    with _lock:
        _verdicts.update({"pass": 0, "fail": 0, "replan": 0})
        _replans = 0
        _turns = 0
