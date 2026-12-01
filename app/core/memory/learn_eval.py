"""Offline-eval for ``/learn``: reuse counting + ``learn_reuse_rate`` (P-19).

Pure, synthetic-data-only computation over the two files ``/learn`` already
uses: ``LEARNED.md`` (pattern definitions written by M-26) and the M-14
session JSONL projection (later sessions). No production data is read, no
database migration is needed — the reuse signal is derived from the same
artifacts the endpoint writes.

The nightly job (:mod:`eval.nightly_agent_learn_eval`) writes a snapshot
JSON; ``/metrics`` reads it (computing lazily when absent) and exposes
``orya_learn_reuse_rate``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.core.memory.models import parse_entries

logger = logging.getLogger(__name__)

#: Fields required of every synthetic dataset record (ARCHITECT6 §9.6.1).
DATASET_FIELDS = (
    "id",
    "session_id",
    "sequence",
    "pattern_name",
    "expected_reuse_count",
    "min_confidence",
)
_PATTERN_NAME_RE = re.compile(r"name:\s*([A-Za-z0-9_]+)\.")
_EXPECTED_RE = re.compile(r"^>=\s*(\d+)$")


def utc_now() -> str:
    """UTC timestamp in the M-25 wire format."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(value: str) -> datetime | None:
    """Parse an ISO-8601 timestamp (``Z`` or offset); ``None`` when unusable."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _flatten(content: Any) -> str:
    """Message content (str or content blocks) as plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return "" if content is None else str(content)


@dataclass(frozen=True)
class PatternReuse:
    """One learned pattern and its measured reuse within the window."""

    memory_id: str
    pattern_name: str
    confidence: float
    learned_ts: str
    reuse_count: int

    @property
    def reused(self) -> bool:
        """Whether the pattern was reused at least once (P-19 metric)."""
        return self.reuse_count >= 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "pattern_name": self.pattern_name,
            "confidence": self.confidence,
            "learned_ts": self.learned_ts,
            "reuse_count": self.reuse_count,
            "reused": self.reused,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PatternReuse:
        return cls(
            memory_id=str(data.get("memory_id") or ""),
            pattern_name=str(data.get("pattern_name") or ""),
            confidence=float(data.get("confidence") or 0.0),
            learned_ts=str(data.get("learned_ts") or ""),
            reuse_count=int(data.get("reuse_count") or 0),
        )


@dataclass(frozen=True)
class LearnEvalReport:
    """Snapshot of the learn-reuse feedback loop."""

    patterns: tuple[PatternReuse, ...] = ()
    window_days: int = 30
    generated_at: str = ""
    dataset_score: float | None = None
    dataset_records: int = 0
    l0_bytes: int = 0
    l1_bytes: int = 0

    @property
    def patterns_total(self) -> int:
        return len(self.patterns)

    @property
    def patterns_reused(self) -> int:
        return sum(1 for item in self.patterns if item.reused)

    @property
    def reuse_rate(self) -> float:
        """Share of learned patterns reused at least once (0.0 when empty)."""
        if not self.patterns:
            return 0.0
        return self.patterns_reused / self.patterns_total

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at or utc_now(),
            "window_days": self.window_days,
            "patterns_total": self.patterns_total,
            "patterns_reused": self.patterns_reused,
            "reuse_rate": round(self.reuse_rate, 4),
            "dataset_records": self.dataset_records,
            "dataset_score": self.dataset_score,
            "l0_bytes": self.l0_bytes,
            "l1_bytes": self.l1_bytes,
            "patterns": [item.to_dict() for item in self.patterns],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LearnEvalReport:
        """Rebuild from a snapshot; malformed input yields an empty report."""
        if not isinstance(data, dict):
            return cls()
        patterns = tuple(
            PatternReuse.from_dict(item)
            for item in (data.get("patterns") or [])
            if isinstance(item, dict)
        )
        score = data.get("dataset_score")
        return cls(
            patterns=patterns,
            window_days=int(data.get("window_days") or 30),
            generated_at=str(data.get("generated_at") or ""),
            dataset_score=None if score is None else float(score),
            dataset_records=int(data.get("dataset_records") or 0),
            l0_bytes=int(data.get("l0_bytes") or 0),
            l1_bytes=int(data.get("l1_bytes") or 0),
        )


def _session_events(path: Path) -> list[dict[str, Any]]:
    """Tolerant JSONL reader — corrupt lines are skipped, like M-14 events."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def compute_learn_reuse(
    *,
    memory_dir: Path | None = None,
    sessions_dir: Path | None = None,
    window_days: int | None = None,
) -> LearnEvalReport:
    """Count later-session mentions of every learned pattern (P-19).

    ``LEARNED.md`` supplies pattern names, confidence and learn timestamps;
    each ``{session_id}.jsonl`` supplies timestamped message text. A mention
    counts when it occurs after the learn timestamp and inside ``window_days``.
    """
    settings = get_settings()
    memory_dir = memory_dir or settings.memory_dir
    sessions_dir = sessions_dir or settings.sessions_dir
    window_days = window_days or settings.learn_eval_window_days

    learned_path = Path(memory_dir) / "LEARNED.md"
    try:
        content = learned_path.read_text(encoding="utf-8")
    except OSError:
        content = ""
    learned = [
        item
        for item in parse_entries(content, default_kind="learned")
        if item.kind == "learned"
    ]

    sessions: list[tuple[str, list[tuple[datetime, str]]]] = []
    try:
        paths = sorted(Path(sessions_dir).glob("*.jsonl"))
    except OSError:
        paths = []
    for path in paths:
        messages: list[tuple[datetime, str]] = []
        for event in _session_events(path):
            ts = _parse_ts(str(event.get("ts") or ""))
            if ts is None:
                continue
            payload = event.get("payload") or {}
            messages.append((ts, _flatten(payload.get("content"))))
        sessions.append((path.stem, messages))

    patterns: list[PatternReuse] = []
    for item in learned:
        match = _PATTERN_NAME_RE.search(item.text)
        if not match:
            continue
        name = match.group(1)
        learned_at = _parse_ts(item.ts)
        if learned_at is None:
            continue
        deadline = learned_at + timedelta(days=window_days)
        word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
        count = 0
        for _, messages in sessions:
            for ts, text in messages:
                if learned_at <= ts <= deadline and word.search(text):
                    count += 1
        patterns.append(
            PatternReuse(
                memory_id=item.id or "",
                pattern_name=name,
                confidence=item.confidence,
                learned_ts=item.ts,
                reuse_count=count,
            )
        )
    l0_bytes = 0
    try:
        l0_bytes = sum(path.stat().st_size for path in Path(memory_dir).glob("*.md"))
    except OSError:  # pragma: no cover - best-effort gauge
        pass
    l1_path = Path(settings.backup_memory_l1_db)
    if not l1_path.is_absolute():
        l1_path = Path.cwd() / l1_path
    try:
        l1_bytes = l1_path.stat().st_size
    except OSError:
        l1_bytes = 0
    return LearnEvalReport(
        patterns=tuple(patterns),
        window_days=window_days,
        generated_at=utc_now(),
        l0_bytes=l0_bytes,
        l1_bytes=l1_bytes,
    )


def load_dataset(path: Path) -> list[dict[str, Any]]:
    """Read and structurally validate a synthetic JSONL eval dataset."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"cannot read eval dataset: {path}") from exc
    records: list[dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON in dataset line {number}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"dataset line {number} is not an object")
        missing = [key for key in DATASET_FIELDS if key not in record]
        if missing:
            raise ValueError(f"dataset line {number} missing {', '.join(missing)}")
        if not isinstance(record["sequence"], list):
            raise ValueError(f"dataset line {number}: sequence must be a list")
        if not _EXPECTED_RE.match(str(record["expected_reuse_count"])):
            raise ValueError(
                f"dataset line {number}: expected_reuse_count must be '>=N'"
            )
        records.append(record)
    return records


def score_dataset(
    dataset: list[dict[str, Any]], report: LearnEvalReport
) -> dict[str, Any]:
    """Check each synthetic record against measured reuse counts."""
    actual = {item.pattern_name: item for item in report.patterns}
    results: list[dict[str, Any]] = []
    for record in dataset:
        name = str(record["pattern_name"])
        expected = _EXPECTED_RE.match(str(record["expected_reuse_count"]))
        if expected is None:  # defensive: load_dataset validates this
            continue
        minimum = int(expected.group(1))
        item = actual.get(name)
        count = item.reuse_count if item else 0
        confidence_ok = bool(
            item and item.confidence >= float(record["min_confidence"])
        )
        results.append(
            {
                "id": record["id"],
                "pattern_name": name,
                "passed": count >= minimum and confidence_ok,
                "expected": record["expected_reuse_count"],
                "actual": count,
            }
        )
    passed = sum(1 for result in results if result["passed"])
    return {
        "records": len(results),
        "passed": passed,
        "score": (passed / len(results)) if results else 0.0,
        "results": results,
    }


# Snapshot access -------------------------------------------------------------

#: Lazy-compute cache: avoids rescanning the session logs on every scrape.
_FALLBACK_CACHE: tuple[float, LearnEvalReport] | None = None
_FALLBACK_TTL_SECONDS = 300.0


def reset_learn_eval_cache() -> None:
    """Drop the lazy snapshot cache (tests / operators)."""
    global _FALLBACK_CACHE
    _FALLBACK_CACHE = None


def write_snapshot(report: LearnEvalReport, path: Path | None = None) -> Path:
    """Serialise a report to the configured snapshot path."""
    target = Path(path or get_settings().learn_eval_snapshot)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


def load_snapshot(path: Path | None = None) -> LearnEvalReport | None:
    """Read a nightly snapshot, or ``None`` when it is absent/unreadable."""
    target = Path(path or get_settings().learn_eval_snapshot)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return LearnEvalReport.from_dict(data)


def get_learn_eval_report() -> LearnEvalReport:
    """Snapshot for ``/metrics``: read if present, compute lazily otherwise."""
    global _FALLBACK_CACHE
    snapshot = load_snapshot()
    if snapshot is not None:
        return snapshot
    now = time.monotonic()
    if _FALLBACK_CACHE is not None and now - _FALLBACK_CACHE[0] < _FALLBACK_TTL_SECONDS:
        return _FALLBACK_CACHE[1]
    try:
        report = compute_learn_reuse()
    except Exception:  # pragma: no cover - metrics never break the app
        logger.debug("lazy learn-eval computation failed", exc_info=True)
        report = LearnEvalReport()
    _FALLBACK_CACHE = (now, report)
    return report
