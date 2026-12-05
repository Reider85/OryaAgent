"""LSP server/tool statistics for Prometheus (P-32)."""

from __future__ import annotations

import threading
import time
from typing import Any

_lock = threading.Lock()
_calls: dict[tuple[str, str, str], int] = {}
_starts: dict[str, float] = {}
_disabled: dict[str, bool] = {}


def record_call(tool: str, language: str, status: str) -> None:
    """Count one LSP tool call (never raises into the agent loop)."""
    key = (tool, language, status)
    with _lock:
        _calls[key] = _calls.get(key, 0) + 1


def record_server_start(language: str) -> None:
    """Mark a running LSP server for uptime accounting."""
    with _lock:
        _starts[language] = time.monotonic()


def record_server_stop(language: str) -> None:
    """Drop uptime accounting for a stopped LSP server."""
    with _lock:
        _starts.pop(language, None)


def record_language_disabled(language: str, *, disabled: bool) -> None:
    """Record PATH-based capability detection for one language."""
    with _lock:
        _disabled[language] = disabled


def get_lsp_stats() -> dict[str, Any]:
    """Process-local snapshot consumed by ``/metrics``."""
    now = time.monotonic()
    with _lock:
        return {
            "calls": dict(_calls),
            "uptime_seconds": {
                language: now - started for language, started in _starts.items()
            },
            "disabled": dict(_disabled),
        }


def reset_lsp_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    with _lock:
        _calls.clear()
        _starts.clear()
        _disabled.clear()
