"""AGENTS.md path confinement and write protection (P-27).

``is_protected_file`` is the single source of truth for the filenames that
require an explicit confirmation before ``write``/``edit`` may change them.
``ensure_within_root`` is the confinement helper shared by the safe reader
and the ``@file`` reference resolver — symlinks are resolved first so a link
inside an untrusted root cannot expose files outside it.
"""

from __future__ import annotations

import os
from pathlib import Path

AGENTS_MD_DIRNAME = "agents"
PROTECTED_FILENAMES = frozenset({"AGENTS.md", "AGENT.md", "CLAUDE.md"})
_NORMALIZED_PROTECTED = frozenset(name.lower() for name in PROTECTED_FILENAMES)


class ConfinementError(ValueError):
    """Raised when a path would escape the trust boundary of a source."""


def is_protected_file(path: str | Path) -> bool:
    """Whether ``path`` names a file whose modification needs confirmation."""
    return Path(path).name.lower() in _NORMALIZED_PROTECTED


def ensure_within_root(path: str | Path, root: str | Path | None) -> Path:
    """Resolve symlinks and require ``path`` to stay inside ``root``.

    ``root=None`` means the source is trusted and may point anywhere.
    """
    resolved = Path(os.path.realpath(Path(path).expanduser()))
    if root is None:
        return resolved
    base = Path(os.path.realpath(Path(root).expanduser()))
    if not resolved.is_relative_to(base):
        raise ConfinementError(f"Path outside source root: {path} (root: {root})")
    return resolved
