"""Discovery of AGENTS.md sources (P-27).

Order is fixed: global instructions first, then the nearest project file
found by walking from ``cwd`` up to ``worktree_root``, then configured globs.
Every source carries a trust flag and (for untrusted files) the root they
are confined to. Filesystem errors are collected as warnings instead of
breaking a turn.
"""

from __future__ import annotations

import asyncio
import glob as glob_module
from pathlib import Path

from app.core.agents_md.confinement import ConfinementError, ensure_within_root
from app.core.agents_md.models import DiscoverOptions, SourceRef


def _ancestors(cwd: Path, worktree_root: Path) -> list[Path]:
    """Directories from ``cwd`` up to (and including) ``worktree_root``."""
    current = cwd.resolve()
    root = worktree_root.resolve()
    result = [current]
    while current != root and root in current.parents:
        current = current.parent
        result.append(current)
    return result


def _first_existing(
    directories: list[Path],
    filenames: tuple[str, ...],
    warnings: list[str] | None = None,
) -> Path | None:
    """First existing filename across the given directories, in order."""
    for directory in directories:
        if directory.exists() and not directory.is_dir():
            if warnings is not None:
                warnings.append(f"discovery: not a directory: {directory}")
            continue
        for filename in filenames:
            candidate = directory / filename
            try:
                if candidate.is_file():
                    return candidate
            except OSError as exc:
                if warnings is not None:
                    warnings.append(f"discovery: cannot stat {candidate}: {exc}")
    return None


def _config_paths(opts: DiscoverOptions) -> list[Path]:
    """Expand ``instruction_globs`` into a deterministic list of files."""
    matches: set[Path] = set()
    for pattern in opts.instruction_globs:
        if pattern.startswith("~"):
            full_pattern = str(Path(pattern).expanduser())
            patterns = [full_pattern]
        elif Path(pattern).is_absolute():
            patterns = [pattern]
        else:
            patterns = [
                str(directory / pattern)
                for directory in _ancestors(opts.cwd, opts.worktree_root)
            ]
        for entry in patterns:
            try:
                for found in glob_module.glob(entry, recursive=True):
                    candidate = Path(found)
                    if candidate.is_file():
                        matches.add(candidate.resolve())
            except OSError:
                continue
    return sorted(matches, key=str)


def _discover_sync(opts: DiscoverOptions) -> tuple[list[SourceRef], list[str]]:
    sources: list[SourceRef] = []
    warnings: list[str] = []
    seen: set[Path] = set()

    def add(ref: SourceRef) -> None:
        try:
            key = ref.path.resolve()
        except OSError as exc:
            warnings.append(f"discovery: cannot resolve {ref.path}: {exc}")
            return
        if key in seen:
            return
        seen.add(key)
        sources.append(ref)

    global_dir = _first_existing(
        [Path(d).expanduser() for d in opts.global_dirs], opts.filenames, warnings
    )
    if global_dir is not None:
        add(SourceRef(path=global_dir, origin="global", trusted=True))

    if not opts.disable_project:
        project = _first_existing(
            _ancestors(opts.cwd, opts.worktree_root), opts.filenames, warnings
        )
        if project is not None:
            add(
                SourceRef(
                    path=project,
                    origin="project",
                    trusted=False,
                    root=opts.worktree_root.resolve(),
                )
            )

    for path in _config_paths(opts):
        try:
            ensure_within_root(path, opts.worktree_root)
        except ConfinementError:
            add(SourceRef(path=path, origin="config", trusted=True))
        else:
            add(
                SourceRef(
                    path=path,
                    origin="config",
                    trusted=False,
                    root=opts.worktree_root.resolve(),
                )
            )
    return sources, warnings


async def discover_sources(
    opts: DiscoverOptions,
) -> tuple[list[SourceRef], list[str]]:
    """Discover instruction files in priority order with collected warnings."""
    return await asyncio.to_thread(_discover_sync, opts)
