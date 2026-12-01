"""Batch prompt pipeline and built-in benchmark (P-20)."""

from __future__ import annotations

from app.batch.comparator import BenchmarkComparator
from app.batch.models import BatchResult, BatchTask, DiffReport
from app.batch.runner import BatchRunner

__all__ = [
    "BatchResult",
    "BatchRunner",
    "BatchTask",
    "DiffReport",
    "BenchmarkComparator",
]
