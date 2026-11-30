"""Unit tests for P-13 backup metrics on /metrics."""

from __future__ import annotations

from app.api import metrics as metrics_mod
from app.core import backup


def test_backup_metrics_render_help_and_type() -> None:
    backup.reset_backup_stats()
    lines = metrics_mod._render_backup_metrics()
    text = "\n".join(lines)
    for metric in (
        "orya_backup_create_total",
        "orya_backup_verify_total",
        "orya_backup_restore_total",
        "orya_backup_prune_total",
        "orya_backup_archive_total",
        "orya_backup_failure_total",
        "orya_backup_bytes_written",
        "orya_backup_last_success_timestamp_seconds",
    ):
        assert f"# HELP {metric} " in text
        assert f"# TYPE {metric} " in text


async def test_metrics_endpoint_includes_backup_counters() -> None:
    backup.reset_backup_stats()
    response = await metrics_mod.metrics()
    body = response.body.decode("utf-8")
    assert "orya_backup_create_total 0" in body
    assert "orya_backup_last_success_timestamp_seconds 0.000" in body
