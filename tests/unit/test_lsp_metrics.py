"""Unit tests for P-32 — LSP Prometheus counters."""

from __future__ import annotations

from app.api.metrics import _render_lsp_metrics
from app.core.lsp.metrics import (
    get_lsp_stats,
    record_call,
    record_language_disabled,
    record_server_start,
    record_server_stop,
    reset_lsp_stats,
)


def setup_function() -> None:
    reset_lsp_stats()


def teardown_function() -> None:
    reset_lsp_stats()


def test_tool_call_counter_and_renderer():
    record_call("lsp_format", "python", "ok")
    record_call("lsp_format", "python", "ok")

    stats = get_lsp_stats()
    assert stats["calls"][("lsp_format", "python", "ok")] == 2
    body = "\n".join(_render_lsp_metrics())
    assert "# TYPE orya_lsp_tool_total counter" in body
    assert (
        'orya_lsp_tool_total{tool="lsp_format",language="python",status="ok"} 2' in body
    )


def test_server_uptime_and_disabled_gauges():
    record_server_start("python")
    record_language_disabled("cpp", disabled=True)
    body = "\n".join(_render_lsp_metrics())

    assert 'orya_lsp_server_uptime_seconds{language="python"}' in body
    assert 'orya_lsp_language_disabled{language="cpp"} 1' in body
    record_server_stop("python")
    assert 'language="python"' not in "\n".join(_render_lsp_metrics())
