"""P-29: nightly MCP trace-completeness scorer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.mcp_trace_eval import compute_trace_completeness, load_spans
from eval.nightly_mcp_trace_eval import DEFAULT_DATASET, main

_TRACE = "a" * 32
_SPAN = "b" * 16


def _record(complete: bool) -> dict[str, object]:
    attrs: dict[str, str] = {"mcp.tool": "echo"}
    if complete:
        attrs.update(
            {
                "MCP-Trace-Id": _TRACE,
                "traceparent": f"00-{_TRACE}-{_SPAN}-01",
            }
        )
    return {"span_type": "mcp.call", "trace_id": _TRACE, "attributes": attrs}


def test_compute_trace_completeness_counts_joined_traces():
    score = compute_trace_completeness([_record(True), _record(True), _record(False)])
    assert (score.calls, score.complete) == (3, 2)
    assert score.rate == pytest.approx(2 / 3)
    assert compute_trace_completeness([]).rate == 0.0


def test_shipped_dataset_meets_nightly_threshold():
    score = compute_trace_completeness(load_spans(DEFAULT_DATASET))
    assert score.calls == 25
    assert score.complete == 24
    assert score.rate >= 0.95


def test_cli_writes_snapshot_and_gates_on_threshold(tmp_path: Path):
    dataset = tmp_path / "spans.jsonl"
    dataset.write_text(
        "\n".join(json.dumps(record) for record in [_record(True), _record(False)])
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "snapshot.json"
    assert main(["--dataset", str(dataset), "--min", "0.4", "--out", str(out)]) == 0
    snapshot = json.loads(out.read_text(encoding="utf-8"))
    assert snapshot["trace_completeness"] == pytest.approx(0.5)
    assert main(["--dataset", str(dataset), "--min", "0.9"]) == 1
