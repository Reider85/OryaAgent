"""Batch prompt pipeline and built-in benchmark (P-20)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.batch.models import BatchResult, BatchTask, DiffReport

if TYPE_CHECKING:
    from app.batch.comparator import BenchmarkComparator
    from app.batch.runner import BatchRunner

__all__ = [
    "BatchResult",
    "BatchRunner",
    "BatchTask",
    "DiffReport",
    "BenchmarkComparator",
]


def __getattr__(name: str) -> Any:
    if name == "BatchRunner":
        from app.batch.runner import BatchRunner

        return BatchRunner
    if name == "BenchmarkComparator":
        from app.batch.comparator import BenchmarkComparator

        return BenchmarkComparator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
