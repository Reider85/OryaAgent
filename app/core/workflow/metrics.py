"""Tri-model statistics for Prometheus (B-25, P-24)."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_verdicts: dict[str, int] = {"pass": 0, "fail": 0, "replan": 0}
_replans = 0
_turns = 0
_early_aborts = 0
_concurrent_tests = 0
_partial_restarts = 0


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


def count_early_abort() -> None:
    """Count one executor stopped by a partial early-fail verdict (P-24)."""
    global _early_aborts
    with _lock:
        _early_aborts += 1


def count_concurrent_test() -> None:
    """Count one tester started on a partial diff (P-24)."""
    global _concurrent_tests
    with _lock:
        _concurrent_tests += 1


def count_partial_restart() -> None:
    """Count one tester aborted by a malformed partial diff (P-24)."""
    global _partial_restarts
    with _lock:
        _partial_restarts += 1


def get_tri_model_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        return {
            "verdicts": dict(_verdicts),
            "replans": _replans,
            "turns": _turns,
            "early_aborts": _early_aborts,
            "concurrent_tests": _concurrent_tests,
            "partial_restarts": _partial_restarts,
        }


def reset_tri_model_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _replans, _turns, _early_aborts, _concurrent_tests, _partial_restarts
    with _lock:
        _verdicts.update({"pass": 0, "fail": 0, "replan": 0})
        _replans = 0
        _turns = 0
        _early_aborts = 0
        _concurrent_tests = 0
        _partial_restarts = 0
