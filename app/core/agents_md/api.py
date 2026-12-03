"""Public API of the AGENTS.md loader (P-27).

Orchestration is discovery → parallel reads → frontmatter → reference
substitution → merge → render. Every failure is collected and surfaced via
``errors`` / ``on_error``; a broken instruction file never fails a turn.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from app.core.agents_md.discovery import discover_sources
from app.core.agents_md.frontmatter import FrontmatterError, parse_frontmatter
from app.core.agents_md.models import (
    DiscoverOptions,
    ParsedSource,
    ParseOptions,
    ParseResult,
    ReaderOptions,
)
from app.core.agents_md.reader import read_source
from app.core.agents_md.references import substitute
from app.core.config import get_settings
from app.core.workspace import current_workspace


def parse_options_for_workspace(workspace: Path | None = None) -> ParseOptions:
    """Build loader options from settings for the given workspace."""
    settings = get_settings()
    root = (workspace or current_workspace()).resolve()
    return ParseOptions(
        discover=DiscoverOptions(
            cwd=root,
            worktree_root=root,
            global_dirs=[settings.agents_md_global_dir],
            filenames=tuple(settings.agents_md_filenames),
            instruction_globs=tuple(settings.agents_md_instruction_globs),
        ),
        reader=ReaderOptions(
            max_per_file_bytes=settings.agents_md_max_file_bytes,
            max_total_bytes=settings.agents_md_max_total_bytes,
            shell_timeout_s=settings.agents_md_shell_timeout_s,
            reference_max_depth=settings.agents_md_reference_max_depth,
            shell_output_max_bytes=settings.agents_md_shell_output_max_bytes,
        ),
    )


def _report(
    errors: list[str], callback: Callable[[str], None] | None, message: str
) -> None:
    errors.append(message)
    if callback is not None:
        callback(message)


async def agents_md_signatures(workspace: Path | None = None) -> list[list[Any]]:
    """Fingerprint discovered sources for the P-09 context epoch."""
    try:
        if not get_settings().agents_md_enabled:
            return []
        options = parse_options_for_workspace(workspace).discover
        sources, _ = await discover_sources(options)
    except Exception:
        return []

    def stat_all() -> list[list[Any]]:
        result: list[list[Any]] = []
        for source in sources:
            try:
                stat = source.path.stat()
            except OSError:
                result.append([str(source.path), 0, 0])
            else:
                result.append([str(source.path), stat.st_mtime_ns, stat.st_size])
        return result

    return await asyncio.to_thread(stat_all)


async def parse_agents_md(
    opts: ParseOptions, *, on_error: Callable[[str], None] | None = None
) -> ParseResult:
    """Discover, read and render all AGENTS.md sources for one turn."""
    sources, warnings = await discover_sources(opts.discover)
    errors: list[str] = []
    semaphore = asyncio.Semaphore(8)

    async def read_one(ref: Any) -> tuple[Any, Any]:
        async with semaphore:
            return ref, await read_source(ref, opts.reader)

    reads = await asyncio.gather(*(read_one(ref) for ref in sources))

    parsed: list[ParsedSource] = []
    seen: set[tuple[str, str]] = set()
    for ref, result in reads:
        if result.error is not None:
            _report(errors, on_error, f"agents_md: {result.error}")
            continue
        try:
            frontmatter = parse_frontmatter(result.content, filename=ref.path)
        except FrontmatterError as exc:
            _report(errors, on_error, f"agents_md: {exc}")
            frontmatter = None
        content = frontmatter.body if frontmatter is not None else result.content
        content = await substitute(
            content,
            ref,
            opts.reader,
            errors=errors,
            on_error=on_error,
        )
        key = (str(ref.path.resolve()), result.hash)
        if key in seen:
            continue
        seen.add(key)
        if opts.include_frontmatter:
            metadata = frontmatter.frontmatter if frontmatter is not None else {}
            block = yaml.safe_dump(
                metadata, sort_keys=False, allow_unicode=True
            ).strip()
            content = f"---\n{block}\n---\n{content}"
        parsed.append(
            ParsedSource(
                ref=ref,
                name=frontmatter.name if frontmatter is not None else ref.path.stem,
                description=(
                    frontmatter.description
                    if frontmatter is not None
                    else ref.path.stem
                ),
                content=content,
                frontmatter=frontmatter.frontmatter if frontmatter is not None else {},
                hash=result.hash,
                truncated=result.truncated,
            )
        )

    kept: list[ParsedSource] = []
    total = 0
    for source in parsed:
        size = len(source.content.encode("utf-8"))
        if kept and total + size > opts.reader.max_total_bytes:
            _report(
                errors,
                on_error,
                f"agents_md: dropped {source.ref.path} (total byte budget exceeded)",
            )
            continue
        kept.append(source)
        total += size

    blocks = [
        f"Instructions from: {source.ref.path}\n{source.content}"
        for source in kept
        if source.content.strip()
    ]
    if not blocks:
        _report(errors, on_error, "agents_md: no instructions to include")
    return ParseResult(
        system_prompt="\n\n".join(blocks),
        sources=tuple(kept),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


__all__ = ["agents_md_signatures", "parse_agents_md", "parse_options_for_workspace"]
