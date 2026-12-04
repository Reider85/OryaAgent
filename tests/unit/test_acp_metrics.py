"""Unit tests for the P-30 ACP metrics and their /metrics rendering."""

from __future__ import annotations

from app.acp.metrics import (
    count_message_chunk,
    count_permission,
    count_session,
    get_acp_stats,
    reset_acp_stats,
)
from app.api.metrics import _render_acp_metrics


def test_acp_counters_and_renderer() -> None:
    reset_acp_stats()
    count_session()
    count_message_chunk(3)
    count_permission("allow")
    count_permission("deny")
    count_permission("bogus")

    stats = get_acp_stats()
    assert stats["sessions"] == 1
    assert stats["message_chunks"] == 3
    assert stats["permissions"] == {"allow": 1, "deny": 2}

    rendered = "\n".join(_render_acp_metrics())
    assert "# TYPE orya_acp_session_total counter" in rendered
    assert "orya_acp_session_total 1" in rendered
    assert "orya_acp_message_chunks_total 3" in rendered
    assert 'orya_acp_permission_total{decision="allow"} 1' in rendered
    assert 'orya_acp_permission_total{decision="deny"} 2' in rendered

    reset_acp_stats()
    assert get_acp_stats() == {
        "sessions": 0,
        "message_chunks": 0,
        "permissions": {"allow": 0, "deny": 0},
    }
