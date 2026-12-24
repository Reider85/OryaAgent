"""Span-derived metrics for P-15 Grafana dashboards.

Turns every finalized span into process-local Prometheus counters/gauges
exposed by ``GET /metrics``: ``orya_agent_spans_total{span_type,status}``
(throughput + error rate) and ``orya_agent_span_duration_ms_avg/max``
per span type (latency). The aggregator is fed from
:func:`app.core.observability.spans._finalize` and never raises.

P-41 adds ``orya_agent_mode_turns_total{mode}`` — one increment per agent
turn, recorded from the active agent-mode context by
:func:`record_agent_mode_turn` (independent of the span kill-switch).
"""

from __future__ import annotations

import threading
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from app.core.agent_modes import DEFAULT_AGENT_MODE, normalize_agent_mode

if TYPE_CHECKING:
    from app.core.observability.spans import SpanRecord

_lock = threading.Lock()
_counts: Counter[tuple[str, str]] = Counter()
_duration_sum: defaultdict[str, float] = defaultdict(float)
_duration_count: Counter[str] = Counter()
_duration_max: dict[str, float] = {}
_agent_mode_turns: Counter[str] = Counter()


def record_span(record: SpanRecord) -> None:
    """Accumulate one finished span into the P-15 throughput/latency counters."""
    span_type = record.span_type or "unset"
    status = record.status or "unset"
    duration_ms = -1.0
    if record.end_time is not None:
        duration_ms = max(0.0, (record.end_time - record.start_time) * 1000.0)
    with _lock:
        _counts[(span_type, status)] += 1
        if duration_ms >= 0:
            _duration_sum[span_type] += duration_ms
            _duration_count[span_type] += 1
            _duration_max[span_type] = max(
                _duration_max.get(span_type, 0.0), duration_ms
            )


def get_span_metrics() -> dict[str, Any]:
    """Snapshot for the Prometheus renderer and tests."""
    with _lock:
        return {
            "spans_total": dict(_counts),
            "duration_avg_ms": {
                span_type: _duration_sum[span_type] / count
                for span_type, count in _duration_count.items()
                if count
            },
            "duration_max_ms": dict(_duration_max),
        }


def record_agent_mode_turn(mode: str) -> None:
    """Count one turn in the active agent mode (P-41; never raises)."""
    try:
        resolved = normalize_agent_mode(mode)
    except ValueError:
        resolved = DEFAULT_AGENT_MODE
    with _lock:
        _agent_mode_turns[resolved] += 1


def get_agent_mode_turn_stats() -> dict[str, int]:
    """Snapshot of per-mode turn counts (P-41)."""
    with _lock:
        return dict(_agent_mode_turns)


def clear_span_metrics() -> None:
    """Drop all accumulated span metrics (tests / explicit reset)."""
    with _lock:
        _counts.clear()
        _duration_sum.clear()
        _duration_count.clear()
        _duration_max.clear()
        _agent_mode_turns.clear()
