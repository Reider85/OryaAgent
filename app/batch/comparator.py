"""Benchmark diffing between two ``results.jsonl`` files (P-20)."""

from __future__ import annotations

from typing import Any

from app.batch.loader import load_results
from app.batch.models import DiffReport


def _rate(records: dict[str, dict[str, Any]]) -> float:
    if not records:
        return 0.0
    return sum(r.get("status") == "pass" for r in records.values()) / len(records)


class BenchmarkComparator:
    """Compare a current benchmark run against a baseline run."""

    def compare(self, current_jsonl: str, baseline_jsonl: str) -> DiffReport:
        """Build a per-task and aggregate diff report."""
        current = load_results(current_jsonl)
        baseline = load_results(baseline_jsonl)
        per_task: list[dict[str, Any]] = []
        improved = 0
        regressed = 0
        latency_diffs: list[float] = []
        cost_diffs: list[float] = []

        for task_id in sorted(set(current) | set(baseline)):
            new = current.get(task_id)
            old = baseline.get(task_id)
            status_after = str(new.get("status", "unknown")) if new else None
            status_before = str(old.get("status", "unknown")) if old else None
            changed = status_after != status_before
            if changed and old is not None and status_after == "pass":
                improved += 1
            if (
                changed
                and new is not None
                and status_before == "pass"
                and status_after != "pass"
            ):
                regressed += 1
            latency_diff: float | None = None
            cost_diff: float | None = None
            if new is not None and old is not None:
                latency_diff = float(new.get("duration_ms", 0)) - float(
                    old.get("duration_ms", 0)
                )
                cost_diff = float(new.get("cost_usd", 0)) - float(
                    old.get("cost_usd", 0)
                )
                latency_diffs.append(latency_diff)
                cost_diffs.append(cost_diff)
            per_task.append(
                {
                    "id": task_id,
                    "status_before": status_before,
                    "status_after": status_after,
                    "status_changed": changed,
                    "latency_diff_ms": round(latency_diff, 3)
                    if latency_diff is not None
                    else None,
                    "cost_diff_usd": round(cost_diff, 6)
                    if cost_diff is not None
                    else None,
                }
            )

        summary = {
            "tasks": len(per_task),
            "improved": improved,
            "regressed": regressed,
            "pass_rate_current": round(_rate(current), 4),
            "pass_rate_baseline": round(_rate(baseline), 4),
            "pass_rate_delta": round(_rate(current) - _rate(baseline), 4),
            "avg_latency_diff_ms": round(
                sum(latency_diffs) / len(latency_diffs) if latency_diffs else 0.0, 3
            ),
            "total_cost_diff_usd": round(sum(cost_diffs), 6),
        }
        return DiffReport(
            current_path=str(current_jsonl),
            baseline_path=str(baseline_jsonl),
            per_task=per_task,
            summary=summary,
        )
