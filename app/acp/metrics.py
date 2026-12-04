"""ACP server statistics for Prometheus (P-30).

Process-local, lock-guarded counters mirroring the other feature metric
modules (``app.core.workflow.metrics``): every mutation is best-effort
and never raises, and ``get_acp_stats`` returns a snapshot consumed by
``/metrics`` in ``app/api/metrics.py``.
"""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_sessions = 0
_message_chunks = 0
_permissions: dict[str, int] = {"allow": 0, "deny": 0}


def count_session() -> None:
    """Count one new ACP session."""
    global _sessions
    with _lock:
        _sessions += 1


def count_message_chunk(count: int = 1) -> None:
    """Count streamed ``agent_message_chunk`` notifications."""
    global _message_chunks
    with _lock:
        _message_chunks += max(0, int(count))


def count_permission(decision: str) -> None:
    """Count one permission decision (``allow`` / ``deny``)."""
    key = decision if decision in _permissions else "deny"
    with _lock:
        _permissions[key] += 1


def get_acp_stats() -> dict[str, Any]:
    """Snapshot of the ACP counters for ``/metrics``."""
    with _lock:
        return {
            "sessions": _sessions,
            "message_chunks": _message_chunks,
            "permissions": dict(_permissions),
        }


def reset_acp_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _sessions, _message_chunks
    with _lock:
        _sessions = 0
        _message_chunks = 0
        _permissions.update({"allow": 0, "deny": 0})
