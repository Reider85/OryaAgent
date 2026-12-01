"""Symbolic shortcut statistics for Prometheus (P-21)."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_turns = 0
_shortcuts = 0
_fallbacks = 0


def count_turn() -> None:
    """Count one turn eligible for a symbolic shortcut (never raises)."""
    global _turns
    with _lock:
        _turns += 1


def count_shortcut() -> None:
    """Count one turn where the executor LLM was bypassed."""
    global _shortcuts
    with _lock:
        _shortcuts += 1


def count_fallback() -> None:
    """Count one symbolic intent that fell back to the executor LLM."""
    global _fallbacks
    with _lock:
        _fallbacks += 1


def get_symbolic_stats() -> dict[str, Any]:
    """Process-local counters consumed by ``/metrics``."""
    with _lock:
        return {
            "turns": _turns,
            "shortcuts": _shortcuts,
            "fallbacks": _fallbacks,
            "usage": (_shortcuts / _turns) if _turns else 0.0,
        }


def reset_symbolic_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _turns, _shortcuts, _fallbacks
    with _lock:
        _turns = 0
        _shortcuts = 0
        _fallbacks = 0
