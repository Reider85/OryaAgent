"""P-20 process-local counters exposed through ``/metrics``."""

from __future__ import annotations

import threading
from collections import Counter
from typing import Any

_lock = threading.Lock()
_runs: Counter[str] = Counter()
_duration_total_ms = 0.0
_duration_count = 0
_total = 0
_passed = 0


def record_batch_run(status: str, duration_ms: float, *, passed: bool) -> None:
    """Record one finished batch task (never raises)."""
    global _duration_total_ms, _duration_count, _total, _passed
    with _lock:
        _runs[status or "unknown"] += 1
        _duration_total_ms += float(duration_ms or 0.0)
        _duration_count += 1
        _total += 1
        if passed:
            _passed += 1


def get_batch_stats() -> dict[str, Any]:
    """Snapshot consumed by the Prometheus renderer."""
    with _lock:
        return {
            "runs": dict(_runs),
            "duration_ms_avg": (
                _duration_total_ms / _duration_count if _duration_count else 0.0
            ),
            "pass_rate": (_passed / _total if _total else 0.0),
            "total": _total,
            "passed": _passed,
        }


def reset_batch_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _duration_total_ms, _duration_count, _total, _passed
    with _lock:
        _runs.clear()
        _duration_total_ms = 0.0
        _duration_count = 0
        _total = 0
        _passed = 0
