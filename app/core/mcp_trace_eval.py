"""Offline trace-completeness scoring for MCP spans (P-29).

Reads a JSONL snapshot of ``mcp.call`` span records (``span_type``,
``trace_id`` and the ``MCP-Trace-Id``/``traceparent`` attributes emitted by
P-29) and reports the share of calls whose trace headers join the root
turn trace. Pure functions live here so the nightly CLI and tests share
one implementation.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-01$")


@dataclass(frozen=True)
class TraceCompleteness:
    """Score over one snapshot of MCP call spans."""

    calls: int
    complete: int

    @property
    def rate(self) -> float:
        """Fraction of calls with a joined root trace."""
        return self.complete / self.calls if self.calls else 0.0


def load_spans(path: Path) -> list[dict[str, Any]]:
    """Load span records from JSONL, skipping malformed lines fail-soft."""
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _attributes(record: dict[str, Any]) -> dict[str, Any]:
    attrs = record.get("attributes")
    return attrs if isinstance(attrs, dict) else {}


def _is_complete(record: dict[str, Any]) -> bool:
    trace_id = str(record.get("trace_id") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
        return False
    attrs = _attributes(record)
    if str(attrs.get("MCP-Trace-Id") or "") != trace_id:
        return False
    match = _TRACEPARENT.fullmatch(str(attrs.get("traceparent") or ""))
    return bool(match and match.group(1) == trace_id)


def compute_trace_completeness(records: Iterable[dict[str, Any]]) -> TraceCompleteness:
    """Count MCP calls with a valid, root-joined W3C trace context."""
    calls = [record for record in records if record.get("span_type") == "mcp.call"]
    return TraceCompleteness(
        calls=len(calls), complete=sum(1 for record in calls if _is_complete(record))
    )
