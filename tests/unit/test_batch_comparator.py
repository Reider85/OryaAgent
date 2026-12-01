"""Unit tests for the P-20 benchmark comparator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.batch.comparator import BenchmarkComparator


def _write(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def test_compare_reports_status_flips_latency_and_cost(tmp_path: Path) -> None:
    baseline = _write(
        tmp_path / "baseline.jsonl",
        [
            {"id": "a", "status": "fail", "duration_ms": 1000, "cost_usd": 0.10},
            {"id": "b", "status": "pass", "duration_ms": 500, "cost_usd": 0.05},
            {"id": "c", "status": "pass", "duration_ms": 200, "cost_usd": 0.01},
        ],
    )
    current = _write(
        tmp_path / "current.jsonl",
        [
            {"id": "a", "status": "pass", "duration_ms": 800, "cost_usd": 0.12},
            {"id": "b", "status": "fail", "duration_ms": 700, "cost_usd": 0.04},
            {"id": "d", "status": "pass", "duration_ms": 100, "cost_usd": 0.01},
        ],
    )

    report = BenchmarkComparator().compare(current, baseline)
    by_id = {row["id"]: row for row in report.per_task}

    assert by_id["a"]["status_changed"] is True
    assert by_id["a"]["latency_diff_ms"] == -200
    assert round(by_id["a"]["cost_diff_usd"], 6) == 0.02
    assert by_id["b"]["status_before"] == "pass"
    assert by_id["b"]["status_after"] == "fail"
    assert by_id["c"]["status_after"] is None
    assert by_id["d"]["status_before"] is None
    assert report.summary["improved"] == 1
    assert report.summary["regressed"] == 1
    assert report.summary["pass_rate_current"] == round(2 / 3, 4)
    assert report.summary["pass_rate_baseline"] > 0.6
    assert round(report.summary["avg_latency_diff_ms"], 3) == 0.0
    assert report.summary["tasks"] == 4
