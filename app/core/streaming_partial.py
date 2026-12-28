"""P-17: streaming partial results — explicit partial/final SSE labels.

P-05 already streams progress from long-running tools through LangChain
``tool_progress`` custom events (``reindex_codebase``). P-17 completes the
SSE transport contract: every frame carries an explicit ``label``
(``partial`` or ``final``) so clients can render intermediate results without
mistaking them for the final answer, and callers can request
``partial_results=false`` for a final-only stream.

* :class:`StreamingMode` selects the stream contract (``partial`` / ``final``);
* :func:`label_for` classifies one normalized turn event;
* :func:`label_frame` stamps/filters one outgoing SSE payload, with an
  optional minimum-duration guard (:class:`PartialResultTracker`) for short
  tools.
"""

from __future__ import annotations

import time
from enum import StrEnum
from typing import Any


class StreamingMode(StrEnum):
    """P-17 stream contract: labelled partials or final frames only."""

    PARTIAL = "partial"
    FINAL = "final"


class PartialLabel(StrEnum):
    """Explicit ``partial`` / ``final`` label stamped on every SSE payload."""

    PARTIAL = "partial"
    FINAL = "final"


def label_for(kind: str, data: dict[str, Any] | None = None) -> PartialLabel:
    """Return the explicit label for one normalized turn event.

    ``tool_progress`` emits both intermediate (``partial=True``) and terminal
    (``partial=False``) frames; every other event kind has a fixed role.
    """
    if kind == "tool_progress":
        if isinstance(data, dict) and data.get("partial") is False:
            return PartialLabel.FINAL
        return PartialLabel.PARTIAL
    if kind in {"token", "thinking", "tool_start"}:
        return PartialLabel.PARTIAL
    return PartialLabel.FINAL


class PartialResultTracker:
    """Bound tool start times by tool name for the short-tool duration guard.

    ``tool_progress`` events carry a tool name but not a LangGraph ``run_id``,
    so the last start of a tool is tracked by name. A ``min_duration_seconds``
    of ``0.0`` disables the guard (the default: progress is only emitted by
    long-running tools); operators can set ``1.0`` to suppress partials from
    tools that finish too fast.
    """

    def __init__(
        self,
        min_duration_seconds: float = 0.0,
        *,
        clock: Any = time.monotonic,
    ) -> None:
        self.min_duration_seconds = max(0.0, float(min_duration_seconds))
        self._clock = clock
        self._started: dict[str, float] = {}

    def observe(self, kind: str, data: dict[str, Any]) -> None:
        """Record a ``tool_start`` and forget the bound on ``tool_end``."""
        tool = str(data.get("tool") or "")
        if kind == "tool_start" and tool:
            self._started[tool] = self._clock()
        elif kind == "tool_end":
            self._started.pop(tool, None)

    def too_short(self, kind: str, data: dict[str, Any]) -> bool:
        """True when a partial progress frame belongs to a short tool."""
        if kind != "tool_progress" or self.min_duration_seconds <= 0:
            return False
        if data.get("partial") is False:
            return False
        tool = str(data.get("tool") or "")
        started_at = self._started.get(tool)
        if started_at is None:
            return False
        return (self._clock() - started_at) < self.min_duration_seconds

    def clear(self) -> None:
        """Forget all tracked tool starts."""
        self._started.clear()


def label_frame(
    kind: str,
    data: Any,
    *,
    mode: StreamingMode = StreamingMode.PARTIAL,
    tracker: PartialResultTracker | None = None,
) -> dict[str, Any] | None:
    """Return a labelled SSE payload, or ``None`` when the frame is suppressed.

    In ``FINAL`` mode every ``partial`` frame is dropped; terminal frames are
    forwarded with ``label="final"``. ``tool_progress`` always keeps its
    ``partial`` boolean in sync with ``label`` (P-05 compatibility).
    """
    payload: dict[str, Any] = (
        dict(data) if isinstance(data, dict) else {"detail": str(data)}
    )
    if tracker is not None:
        tracker.observe(kind, payload)
        if tracker.too_short(kind, payload):
            return None
    label = label_for(kind, payload)
    if mode == StreamingMode.FINAL and label == PartialLabel.PARTIAL:
        return None
    payload["label"] = str(label)
    if kind == "tool_progress":
        payload["partial"] = label == PartialLabel.PARTIAL
    return payload
