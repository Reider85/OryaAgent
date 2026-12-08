"""Per-project memory identity and visibility (P-18).

L2 memories are partitioned by ``project``; items tagged with the global
project are visible everywhere. A single helper keeps retrieval and indexing
on the same definition so a session can never read another project's items.
"""

from __future__ import annotations

from app.core.config import get_settings
from app.core.workspace import bound_workspace


def current_project() -> str:
    """Project tag for the current task (setting overrides opened workspace)."""
    settings = get_settings()
    workspace = bound_workspace()
    name = workspace.name if workspace is not None else "default"
    return settings.memory_search_project or name


def is_visible_project(
    project: object,
    *,
    current: str | None = None,
    global_project: str | None = None,
) -> bool:
    """Whether a memory with ``project`` may be returned to this task."""
    settings = get_settings()
    own = current if current is not None else current_project()
    shared = (
        global_project
        if global_project is not None
        else settings.memory_search_global_project
    )
    if not isinstance(project, str) or not project:
        return True
    return project in (own, shared)
