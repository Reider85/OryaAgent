"""P-20 data contracts for the batch pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class BatchTask:
    """One prompt from ``prompts.yml``."""

    id: str
    prompt: str
    criteria: list[str] = field(default_factory=list)
    expected: str | None = None
    tier: str | None = None
    timeout_s: float | None = None
    category: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serializable form (used by the API and tests)."""
        return {
            "id": self.id,
            "prompt": self.prompt,
            "criteria": list(self.criteria),
            "expected": self.expected,
            "tier": self.tier,
            "timeout_s": self.timeout_s,
            "category": self.category,
        }


@dataclass
class BatchResult:
    """One line of ``results.jsonl`` (ARCHITECT7 §7.4)."""

    id: str
    status: str
    duration_ms: float = 0.0
    tokens: dict[str, dict[str, int]] = field(default_factory=dict)
    cost_usd: float = 0.0
    attempts: int = 0
    diff: str = ""
    test_log: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Exact P-20 JSONL shape."""
        return {
            "id": self.id,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 3),
            "tokens": self.tokens,
            "cost_usd": round(self.cost_usd, 6),
            "attempts": self.attempts,
            "diff": self.diff,
            "test_log": self.test_log,
        }


@dataclass
class BatchSummary:
    """Aggregate outcome of one batch run."""

    total: int
    passed: int
    failed: int
    errored: int
    timed_out: int
    pass_rate: float
    total_cost_usd: float
    duration_ms: float
    results_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serializable summary for the sync endpoint / CLI."""
        return {
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "errored": self.errored,
            "timed_out": self.timed_out,
            "pass_rate": round(self.pass_rate, 4),
            "total_cost_usd": round(self.total_cost_usd, 6),
            "duration_ms": round(self.duration_ms, 3),
            "results_path": self.results_path,
        }


@dataclass
class DiffReport:
    """Result of ``BenchmarkComparator.compare``."""

    current_path: str
    baseline_path: str
    per_task: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serializable diff for the API / CLI."""
        return {
            "current": self.current_path,
            "baseline": self.baseline_path,
            "per_task": self.per_task,
            "summary": self.summary,
        }


@dataclass
class BatchJobState:
    """In-process async batch job (``GET /batch/status/{job_id}``)."""

    job_id: str
    status: str = "running"
    progress: int = 0
    completed: int = 0
    total: int = 0
    result_path: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Public job status payload."""
        payload: dict[str, Any] = {
            "status": self.status,
            "progress": self.progress,
            "completed": self.completed,
            "total": self.total,
        }
        if self.result_path:
            payload["result_path"] = self.result_path
        if self.error:
            payload["error"] = self.error
        return payload
