"""P-19: offline-eval for /learn — reuse counting, dataset and snapshot."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache
from app.core.memory.learn_eval import (
    compute_learn_reuse,
    get_learn_eval_report,
    load_dataset,
    load_snapshot,
    reset_learn_eval_cache,
    score_dataset,
    write_snapshot,
)
from app.core.memory.models import MemoryItem

REPO_ROOT = Path(__file__).parents[2]
DATASET_PATH = REPO_ROOT / "eval" / "datasets" / "agent_learn_quality.jsonl"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings and point memory/session paths at tmp_path."""
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("ORYA_SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setenv("ORYA_LEARN_EVAL_SNAPSHOT", str(tmp_path / "snapshot.json"))
    monkeypatch.setenv("ORYA_LEARN_EVAL_WINDOW_DAYS", "30")
    (tmp_path / "memory").mkdir()
    (tmp_path / "sessions").mkdir()
    clear_settings_cache()
    reset_learn_eval_cache()
    yield
    reset_learn_eval_cache()
    clear_settings_cache()


def _learned(tmp_path: Path, name: str, ts: str, confidence: float = 0.9) -> None:
    item = MemoryItem.create(
        "learned",
        f"Сценарий: «{name}».\nКонтекст: name: {name}.",
        id="learn_001",
        confidence=confidence,
        source="/learn",
        ts=ts,
    )
    (tmp_path / "memory" / "LEARNED.md").write_text(
        item.to_markdown(), encoding="utf-8"
    )


def _session(tmp_path: Path, session_id: str, ts: str, text: str) -> None:
    event = {"ts": ts, "type": "user", "payload": {"content": text}}
    (tmp_path / "sessions" / f"{session_id}.jsonl").write_text(
        json.dumps(event) + "\n", encoding="utf-8"
    )


def test_compute_learn_reuse_counts_later_mentions(tmp_path: Path):
    _learned(tmp_path, "grep_read_edit", "2026-10-20T10:00:00Z")
    _session(tmp_path, "s1", "2026-10-21T10:00:00Z", "please use grep_read_edit here")
    _session(tmp_path, "s2", "2026-10-22T10:00:00Z", "grep_read_edit again")
    _session(tmp_path, "s0", "2026-10-19T10:00:00Z", "grep_read_edit before learning")

    report = compute_learn_reuse()

    assert report.patterns_total == 1
    assert report.patterns[0].pattern_name == "grep_read_edit"
    assert report.patterns[0].reuse_count == 2
    assert report.reuse_rate == 1.0


def test_out_of_window_mentions_do_not_count(tmp_path: Path):
    _learned(tmp_path, "debug_cycle", "2026-10-20T10:00:00Z")
    _session(tmp_path, "s3", "2026-12-31T10:00:00Z", "debug_cycle way too late")

    report = compute_learn_reuse(window_days=30)

    assert report.patterns_total == 1
    assert report.patterns[0].reuse_count == 0
    assert report.reuse_rate == 0.0


def test_reuse_rate_is_fraction_of_patterns_reused(tmp_path: Path):
    first = MemoryItem.create(
        "learned", " name: one.", id="learn_001", ts="2026-10-20T10:00:00Z"
    )
    second = MemoryItem.create(
        "learned", " name: two.", id="learn_002", ts="2026-10-20T10:00:00Z"
    )
    (tmp_path / "memory" / "LEARNED.md").write_text(
        first.to_markdown() + second.to_markdown(), encoding="utf-8"
    )
    _session(tmp_path, "s1", "2026-10-21T10:00:00Z", "one was reused")

    report = compute_learn_reuse()

    assert report.patterns_total == 2
    assert report.patterns_reused == 1
    assert report.reuse_rate == 0.5


def test_dataset_has_twenty_valid_synthetic_records():
    records = load_dataset(DATASET_PATH)
    assert len(records) == 20
    assert len({record["id"] for record in records}) == 20
    assert all(isinstance(record["sequence"], list) for record in records)


def test_dataset_rejects_bad_expected_reuse_count(tmp_path: Path):
    path = tmp_path / "bad.jsonl"
    path.write_text(
        json.dumps(
            {
                "id": "bad",
                "session_id": "s",
                "sequence": [],
                "pattern_name": "p",
                "expected_reuse_count": "5",
                "min_confidence": 0.5,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="expected_reuse_count"):
        load_dataset(path)


def test_score_dataset_checks_counts_and_confidence(tmp_path: Path):
    _learned(tmp_path, "grep_read_edit", "2026-10-20T10:00:00Z", confidence=0.9)
    _session(tmp_path, "s1", "2026-10-21T10:00:00Z", "grep_read_edit")
    _session(tmp_path, "s2", "2026-10-22T10:00:00Z", "grep_read_edit")
    report = compute_learn_reuse()
    dataset = [
        {
            "id": "ok",
            "pattern_name": "grep_read_edit",
            "expected_reuse_count": ">=2",
            "min_confidence": 0.8,
        },
        {
            "id": "low-confidence",
            "pattern_name": "grep_read_edit",
            "expected_reuse_count": ">=1",
            "min_confidence": 0.95,
        },
    ]

    scoring = score_dataset(dataset, report)

    assert scoring["score"] == 0.5
    assert scoring["results"][0]["passed"] is True
    assert scoring["results"][1]["passed"] is False


def test_snapshot_roundtrip_and_metrics_source(tmp_path: Path):
    _learned(tmp_path, "grep_read_edit", "2026-10-20T10:00:00Z")
    _session(tmp_path, "s1", "2026-10-21T10:00:00Z", "grep_read_edit")
    report = compute_learn_reuse()
    target = write_snapshot(report)

    assert target.is_file()
    loaded = load_snapshot()
    assert loaded is not None
    assert loaded.reuse_rate == report.reuse_rate
    assert loaded.patterns[0].reuse_count == 1
    assert get_learn_eval_report().reuse_rate == report.reuse_rate


def test_nightly_script_writes_snapshot(tmp_path: Path):
    from eval.nightly_agent_learn_eval import main

    _learned(tmp_path, "grep_read_edit", "2026-10-20T10:00:00Z")
    _session(tmp_path, "s1", "2026-10-21T10:00:00Z", "grep_read_edit")

    assert main(["--dataset", str(DATASET_PATH)]) == 0
    snapshot = load_snapshot()
    assert snapshot is not None
    assert snapshot.dataset_records == 20
    assert snapshot.reuse_rate == 1.0
