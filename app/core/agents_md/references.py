"""``@file`` and ``!`shell``` substitution with a source trust model (P-27).

Untrusted sources may only reference files inside their own root. Shell
substitution is trusted-only, time-boxed and framed as untrusted content.
Reference cycles and depth limits are reported instead of recursing forever.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from langchain_core.messages import BaseMessage, SystemMessage

from app.core.agents_md.confinement import ConfinementError, ensure_within_root
from app.core.agents_md.frontmatter import parse_frontmatter
from app.core.agents_md.models import ReaderOptions, SourceRef
from app.core.agents_md.reader import read_source
from app.core.security import wrap_untrusted

FILE_REGEX = re.compile(r"(?<![\w`])@(\.?[^\s`,.]*(?:\.[^\s`,.]+)*)")
SHELL_REGEX = re.compile(r"!`([^`]+)`")
_TOKEN_RE = re.compile(r"!`[^`]+`|(?<![\w`])@(\.?[^\s`,.]*(?:\.[^\s`,.]+)*)")
_FILENAMES = ("AGENTS.md", "AGENT.md", "CLAUDE.md")


def _report(
    errors: list[str] | None, callback: Callable[[str], None] | None, message: str
) -> None:
    if errors is not None:
        errors.append(message)
    if callback is not None:
        callback(message)


async def _shell_substitution(command: str, opts: ReaderOptions, ref: SourceRef) -> str:
    if not ref.trusted:
        return "[shell substitution disabled for untrusted source]"
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), opts.shell_timeout_s
        )
    except NotImplementedError:
        try:
            completed = await asyncio.to_thread(
                subprocess.run,
                command,
                shell=True,
                capture_output=True,
                timeout=opts.shell_timeout_s,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f"[shell substitution failed: {exc}]"
        stdout, stderr = completed.stdout, completed.stderr
    except (TimeoutError, OSError) as exc:
        return f"[shell substitution failed: {exc}]"
    output = (stdout or b"") + (stderr or b"")
    text = output.decode("utf-8", errors="replace")[: opts.shell_output_max_bytes]
    return wrap_untrusted(text)


async def substitute(
    text: str,
    ref: SourceRef,
    opts: ReaderOptions,
    *,
    stack: tuple[Path, ...] = (),
    errors: list[str] | None = None,
    on_error: Callable[[str], None] | None = None,
) -> str:
    """Expand references in one source, respecting its trust boundary."""
    parts: list[str] = []
    cursor = 0
    for match in _TOKEN_RE.finditer(text):
        parts.append(text[cursor : match.start()])
        cursor = match.end()
        token = match.group(0)
        if token.startswith("!`"):
            parts.append(await _shell_substitution(token[2:-1], opts, ref))
            continue

        target = Path(token[1:])
        if not target.is_absolute():
            target = ref.path.parent / target
        try:
            resolved = ensure_within_root(target, None if ref.trusted else ref.root)
        except ConfinementError as exc:
            _report(errors, on_error, f"references: {exc}")
            parts.append(f"[blocked: {target}]")
            continue
        if resolved in stack:
            _report(errors, on_error, f"references: circular reference: {resolved}")
            parts.append("[circular reference skipped]")
            continue
        if len(stack) >= opts.reference_max_depth:
            _report(errors, on_error, f"references: max depth reached: {resolved}")
            parts.append("[max reference depth reached]")
            continue

        nested = SourceRef(
            path=resolved, origin=ref.origin, trusted=ref.trusted, root=ref.root
        )
        result = await read_source(nested, opts)
        if result.error is not None:
            reason = "missing" if not resolved.exists() else "error"
            _report(errors, on_error, f"references: {reason}: {resolved}")
            parts.append(f"[{reason}: {resolved}]")
            continue
        parsed = parse_frontmatter(result.content, filename=resolved)
        parts.append(
            await substitute(
                parsed.body,
                nested,
                opts,
                stack=stack + (resolved,),
                errors=errors,
                on_error=on_error,
            )
        )
    parts.append(text[cursor:])
    return "".join(parts)


async def attach(
    messages: Sequence[BaseMessage],
    filepath: Path,
    message_id: str,
    *,
    claims: dict[str, set[str]],
    opts: ReaderOptions,
    worktree_root: Path | None = None,
    errors: list[str] | None = None,
    on_error: Callable[[str], None] | None = None,
) -> list[BaseMessage]:
    """Attach the nearest AGENTS.md once per ``message_id`` (P-27 A.3)."""
    directories = [filepath.parent, *filepath.parents]
    if worktree_root is not None:
        root = Path(worktree_root).resolve()
        directories = [d for d in directories if d == root or root in d.parents]
    source = next(
        (d / name for d in directories for name in _FILENAMES if (d / name).is_file()),
        None,
    )
    if source is None:
        return list(messages)
    key = str(source.resolve())
    claimed = claims.setdefault(message_id, set())
    if key in claimed:
        return list(messages)
    claimed.add(key)
    ref = SourceRef(path=source, origin="project", trusted=True)
    result = await read_source(ref, opts)
    if result.error is not None:
        _report(errors, on_error, f"attach: {result.error}")
        return list(messages)
    parsed = parse_frontmatter(result.content, filename=source)
    content = await substitute(parsed.body, ref, opts, errors=errors, on_error=on_error)
    if not content.strip():
        return list(messages)
    return [*messages, SystemMessage(content=f"Instructions from: {source}\n{content}")]


__all__ = ["FILE_REGEX", "SHELL_REGEX", "attach", "substitute"]
