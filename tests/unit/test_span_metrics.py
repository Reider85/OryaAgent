"""Unit tests for P-15 — span-derived throughput/latency/error metrics."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache
from app.core.observability.span_metrics import (
    clear_span_metrics,
    get_span_metrics,
    record_span,
)
from app.core.observability.spans import SpanRecord, clear_span_buffer, emit_span


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings/spans so exporter wiring cannot leak into a test."""
    for name in list(os.environ):
        if name.startswith(("ORYA_", "LANGFUSE_", "AGENT_OBS_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    clear_span_buffer()
    clear_span_metrics()
    yield
    clear_span_metrics()
    clear_span_buffer()
    clear_settings_cache()


def _record(
    span_type: str = "llm.call",
    status: str = "ok",
    duration_ms: float = 100.0,
) -> SpanRecord:
    start = time.time()
    return SpanRecord(
        provider="openai",
        model="gpt-4o",
        trace_id="0" * 32,
        span_id="0" * 16,
        start_time=start,
        end_time=start + duration_ms / 1000.0,
        span_type=span_type,
        status=status,
    )


def test_record_span_counts_by_type_and_status():
    record_span(_record())
    record_span(_record(status="error"))
    record_span(_record(span_type="tool.call"))

    stats = get_span_metrics()
    assert stats["spans_total"] == {
        ("llm.call", "ok"): 1,
        ("llm.call", "error"): 1,
        ("tool.call", "ok"): 1,
    }


def test_record_span_duration_avg_and_max():
    record_span(_record(duration_ms=100.0))
    record_span(_record(duration_ms=300.0))
    record_span(_record(span_type="tool.call", duration_ms=50.0))

    stats = get_span_metrics()
    assert stats["duration_avg_ms"]["llm.call"] == pytest.approx(200.0)
    assert stats["duration_max_ms"]["llm.call"] == pytest.approx(300.0)
    assert stats["duration_avg_ms"]["tool.call"] == pytest.approx(50.0)


def test_record_span_without_end_time_skips_duration():
    span = _record()
    span.end_time = None
    record_span(span)

    stats = get_span_metrics()
    assert stats["spans_total"] == {("llm.call", "ok"): 1}
    assert stats["duration_avg_ms"] == {}
    assert stats["duration_max_ms"] == {}


def test_emit_span_feeds_the_same_aggregator():
    emit_span(
        span_type="agent.loop",
        name="agent.loop:test",
        attributes={},
        status="ok",
        start_time=time.time() - 0.25,
    )

    stats = get_span_metrics()
    assert stats["spans_total"][("agent.loop", "ok")] == 1
    assert stats["duration_avg_ms"]["agent.loop"] >= 200.0


def test_clear_span_metrics_isolates_accumulation():
    record_span(_record())
    clear_span_metrics()
    assert get_span_metrics() == {
        "spans_total": {},
        "duration_avg_ms": {},
        "duration_max_ms": {},
    }
    record_span(_record(span_type="memory.write"))
    assert get_span_metrics()["spans_total"] == {("memory.write", "ok"): 1}
