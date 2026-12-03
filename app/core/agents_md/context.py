"""Per-turn AGENTS.md result seam (P-27).

The parsed instructions live in a ``ContextVar``: each turn loads them once
in the API layer, so discovery is never cached process-wide (the
``AGENTS.md not loaded after /new`` regression) and hot reload works.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.agents_md.models import ParseResult

_PARSED: contextvars.ContextVar[ParseResult | None] = contextvars.ContextVar(
    "orya_agents_md", default=None
)
_APPROVED: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "orya_agents_md_approved", default=frozenset()
)


@contextmanager
def agents_md_scope(result: ParseResult | None) -> Iterator[None]:
    """Bind the parsed instructions for the current turn."""
    token = _PARSED.set(result)
    try:
        yield
    finally:
        _PARSED.reset(token)


def peek_agents_md() -> ParseResult | None:
    """Parsed instructions bound to this turn, or ``None`` when not loaded."""
    return _PARSED.get()


def approve_protected_file(path: str | Path) -> None:
    """Mark one protected file as explicitly approved for this turn."""
    _APPROVED.set(_APPROVED.get() | {str(Path(path).resolve())})


def is_protected_file_approved(path: str | Path) -> bool:
    """Whether the current turn has an explicit approval for ``path``."""
    return str(Path(path).resolve()) in _APPROVED.get()


def clear_protected_approvals() -> None:
    """Drop all approvals bound to the current turn (test teardown)."""
    _APPROVED.set(frozenset())


__all__ = [
    "agents_md_scope",
    "approve_protected_file",
    "clear_protected_approvals",
    "is_protected_file_approved",
    "peek_agents_md",
]
