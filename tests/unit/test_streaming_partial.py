"""P-17: explicit partial/final SSE labels and final-only mode (unit)."""

from __future__ import annotations

from app.core.streaming_partial import (
    PartialLabel,
    PartialResultTracker,
    StreamingMode,
    label_for,
    label_frame,
)


def test_label_for_every_sse_event_kind() -> None:
    """Every SSE event kind maps to an explicit partial/final label."""
    assert label_for("token") == PartialLabel.PARTIAL
    assert label_for("tool_start") == PartialLabel.PARTIAL
    assert label_for("tool_progress", {"partial": True}) == PartialLabel.PARTIAL
    assert label_for("tool_progress", {"partial": False}) == PartialLabel.FINAL
    assert label_for("tool_progress", {}) == PartialLabel.PARTIAL
    for kind in ("tool_end", "budget", "interrupt", "done", "error"):
        assert label_for(kind) == PartialLabel.FINAL


def test_label_frame_stamps_partial_and_final() -> None:
    """Payloads carry ``label`` and P-05 ``partial`` stays in sync."""
    partial = label_frame("token", {"content": "Hel"})
    assert partial == {"content": "Hel", "label": "partial"}

    progress = label_frame(
        "tool_progress", {"tool": "reindex_codebase", "message": "1/2", "progress": 0.5}
    )
    assert progress is not None
    assert progress["label"] == "partial"
    assert progress["partial"] is True

    final_progress = label_frame(
        "tool_progress",
        {
            "tool": "reindex_codebase",
            "message": "done",
            "progress": 1.0,
            "partial": False,
        },
    )
    assert final_progress is not None
    assert final_progress["label"] == "final"
    assert final_progress["partial"] is False

    done = label_frame("done", {"status": "ok", "reply": "hi"})
    assert done == {"status": "ok", "reply": "hi", "label": "final"}


def test_final_only_mode_drops_partial_frames() -> None:
    """``partial_results=false`` keeps terminal frames but no intermediate ones."""
    assert label_frame("token", {"content": "Hel"}, mode=StreamingMode.FINAL) is None
    assert label_frame("thinking", {"content": "hmm"}, mode=StreamingMode.FINAL) is None
    assert label_frame("tool_start", {"tool": "bash"}, mode=StreamingMode.FINAL) is None
    assert (
        label_frame(
            "tool_progress",
            {"tool": "reindex_codebase", "partial": True},
            mode=StreamingMode.FINAL,
        )
        is None
    )

    done = label_frame(
        "done", {"status": "ok", "reply": "hi"}, mode=StreamingMode.FINAL
    )
    assert done is not None
    assert done["label"] == "final"
    end = label_frame("tool_end", {"tool": "bash"}, mode=StreamingMode.FINAL)
    assert end is not None
    assert end["label"] == "final"


def test_short_tool_progress_is_suppressed_above_threshold() -> None:
    """A fast tool never streams a partial frame when the guard is enabled."""
    now = [100.0]
    tracker = PartialResultTracker(1.0, clock=lambda: now[0])

    # tool_start is observed even in final-only mode; short progress is dropped.
    assert (
        label_frame(
            "tool_start",
            {"tool": "fast", "run_id": "r1"},
            mode=StreamingMode.FINAL,
            tracker=tracker,
        )
        is None
    )
    assert tracker.too_short("tool_progress", {"tool": "fast", "partial": True}) is True
    assert (
        label_frame("tool_progress", {"tool": "fast", "partial": True}, tracker=tracker)
        is None
    )

    # Terminal progress is never suppressed.
    final = label_frame(
        "tool_progress", {"tool": "fast", "partial": False}, tracker=tracker
    )
    assert final is not None
    assert final["label"] == "final"

    # After 1 second the same tool may stream a partial result.
    now[0] = 101.0
    late = label_frame(
        "tool_progress", {"tool": "fast", "partial": True}, tracker=tracker
    )
    assert late is not None
    assert late["label"] == "partial"

    label_frame("tool_end", {"tool": "fast"}, tracker=tracker)
    assert (
        tracker.too_short("tool_progress", {"tool": "fast", "partial": True}) is False
    )


def test_zero_threshold_disables_the_guard() -> None:
    """Default configuration relies on tool-side emission only."""
    tracker = PartialResultTracker(0.0, clock=lambda: 0.0)
    label_frame("tool_start", {"tool": "fast"}, tracker=tracker)
    frame = label_frame(
        "tool_progress", {"tool": "fast", "partial": True}, tracker=tracker
    )
    assert frame is not None
    assert frame["label"] == "partial"
