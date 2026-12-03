"""Shared data types of the AGENTS.md loader (P-27)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


@dataclass(frozen=True)
class DiscoverOptions:
    """Inputs of source discovery: cwd, worktree root and configured sources."""

    cwd: Path
    worktree_root: Path
    global_dirs: list[Path]
    filenames: tuple[str, ...] = ("AGENTS.md", "AGENT.md", "CLAUDE.md")
    instruction_globs: tuple[str, ...] = ()
    disable_project: bool = False


@dataclass(frozen=True)
class SourceRef:
    """One discovered instruction file and its trust boundary."""

    path: Path
    origin: Literal["global", "project", "config"]
    trusted: bool
    root: Path | None = None


@dataclass(frozen=True)
class ReaderOptions:
    """Byte budgets, cache policy and substitution limits."""

    max_per_file_bytes: int = 262_144
    max_total_bytes: int = 1_048_576
    shell_timeout_s: float = 5.0
    reference_max_depth: int = 5
    shell_output_max_bytes: int = 4_096
    cache_enabled: bool = True


@dataclass(frozen=True)
class ReadResult:
    """Bytes read from one source, with cache/hot-reload metadata."""

    content: str
    size: int
    hash: str
    truncated: bool
    mtime: float
    error: str | None = None


@dataclass(frozen=True)
class ParsedSource:
    """A source after frontmatter parsing and reference substitution."""

    ref: SourceRef
    name: str
    description: str
    content: str
    frontmatter: dict[str, Any]
    hash: str
    truncated: bool


@dataclass(frozen=True)
class ParseOptions:
    """Top-level inputs of :func:`app.core.agents_md.api.parse_agents_md`."""

    discover: DiscoverOptions
    reader: ReaderOptions = field(default_factory=ReaderOptions)
    include_frontmatter: bool = False


@dataclass(frozen=True)
class ParseResult:
    """Rendered system-prompt block plus every collected error and warning."""

    system_prompt: str = ""
    sources: tuple[ParsedSource, ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
