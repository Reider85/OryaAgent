"""Tool: reindex_codebase - git-aware full reindex with progress (P-05).

Contract: ``reindex_codebase(path=".", history_depth=1, full=False,
resume=True) -> str``.

Changed files come from ``git diff --name-only HEAD~N HEAD`` plus unstaged and
untracked (non-ignored) files; ``full=True`` walks every tracked file. Files
removed by git are cleaned up through the P-04 doc-id cache. Indexing is
parallelised in batches and reported through LangChain custom events which
the API layer forwards as ``tool_progress`` SSE frames. Interrupted runs
resume from cached checkpoints (:mod:`app.core.reindex_state`).
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from pathlib import Path
from typing import Annotated

from langchain_core.callbacks.manager import dispatch_custom_event
from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.config import get_settings
from app.core.mcp_config import get_mcp_config
from app.core.observability.metrics import (
    MCPMetricsContext,
    increment_mcp_call,
    increment_mcp_connection_error,
    observe_mcp_latency,
    set_mcp_server_health,
)
from app.core.observability.spans import emit_mcp_span
from app.core.oriahs_client import (
    _INDEXABLE_SUFFIXES,
    ORIAHS_FALLBACK_MESSAGE,
    get_oriahs_client,
)
from app.core.oriahs_docids import forget_doc_ids, get_doc_ids
from app.core.reindex_state import ReindexState, clear_state, load_state, save_state
from app.core.security import (
    check_injection,
    injection_warning,
    sanitize_untrusted,
    session_id_from_config,
)
from app.mcp.client import get_mcp_client
from app.tools._validators import validate_path
from app.tools.oriahs_index import _index_file

logger = logging.getLogger(__name__)

_TOOL_NAME = "reindex_codebase"


def _git(args: list[str], cwd: Path) -> str | None:
    """Run a read-only git command; never raises and never changes cwd."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("git %s failed: %s", " ".join(args), exc)
        return None
    if result.returncode != 0:
        logger.warning("git %s failed: %s", " ".join(args), result.stderr.strip())
        return None
    return result.stdout


def _git_paths(output: str | None, root: Path) -> set[str]:
    """Normalize ``git --name-only`` output into in-root relative paths."""
    paths: set[str] = set()
    for line in (output or "").splitlines():
        raw = line.strip().strip('"')
        if not raw:
            continue
        candidate = (root / raw).resolve()
        if candidate == root or root in candidate.parents:
            paths.add(raw.replace("\\", "/"))
    return paths


def _commit_range(root: Path, depth: int) -> list[str]:
    """Return the ``git diff`` argv for a bounded commit range."""
    count_raw = _git(["rev-list", "--count", "HEAD"], root)
    try:
        count = int((count_raw or "0").strip())
    except ValueError:
        count = 0
    if count <= 1:
        return ["show", "--pretty=format:", "--name-only", "HEAD"]
    effective = min(depth, count)
    return ["diff", "--name-only", f"HEAD~{effective}", "HEAD"]


def _collect_files(
    root: Path, depth: int, full: bool
) -> tuple[list[Path], list[Path], str]:
    """Return ``(to_index, deleted, head_sha)`` for one repository snapshot."""
    head = (_git(["rev-parse", "HEAD"], root) or "").strip()

    added: set[str] = set()
    removed: set[str] = set()
    if full:
        added |= _git_paths(_git(["ls-files"], root), root)
        added |= _git_paths(
            _git(["ls-files", "--others", "--exclude-standard"], root), root
        )
        return _to_paths(root, added), [], head

    range_argv = _commit_range(root, depth)
    added |= _git_paths(_git([*range_argv, "--diff-filter=ACMRT"], root), root)
    removed |= _git_paths(_git([*range_argv, "--diff-filter=D"], root), root)
    added |= _git_paths(
        _git(["diff", "--name-only", "--diff-filter=ACMRT"], root), root
    )
    removed |= _git_paths(_git(["diff", "--name-only", "--diff-filter=D"], root), root)
    added |= _git_paths(
        _git(["ls-files", "--others", "--exclude-standard"], root), root
    )
    removed -= added
    return _to_paths(root, added), _to_paths(root, removed, require_exists=False), head


def _to_paths(
    root: Path, names: set[str], *, require_exists: bool = True
) -> list[Path]:
    """Filter relative names to indexable files, preserving a stable order."""
    paths: list[Path] = []
    for name in sorted(names):
        path = root / name
        if require_exists and not path.is_file():
            continue
        if require_exists and path.suffix.lower() not in _INDEXABLE_SUFFIXES:
            continue
        paths.append(path)
    return paths


def _emit_progress(message: str, progress: float, *, partial: bool) -> None:
    """Publish a P-05 progress frame as a LangChain custom event."""
    try:
        dispatch_custom_event(
            "tool_progress",
            {
                "kind": "tool_progress",
                "tool": _TOOL_NAME,
                "message": message,
                "progress": max(0.0, min(1.0, progress)),
                "partial": partial,
            },
        )
    except Exception as exc:  # noqa: BLE001 - progress is best-effort
        logger.debug("could not emit reindex progress: %s", exc)


def _format_summary(
    *,
    indexed: int,
    skipped: int,
    failed: int,
    deleted: int,
    total: int,
    errors: list[str],
) -> str:
    """Build the concise tool result shown to the model and the user."""
    lines = [
        f"Reindex complete: {indexed}/{total} files indexed "
        f"({skipped} resumed, {failed} failed, {deleted} stale docs removed)."
    ]
    if errors:
        lines.append("Errors:")
        lines.extend(f"- {error}" for error in errors[:10])
        if len(errors) > 10:
            lines.append(f"... and {len(errors) - 10} more")
    return "\n".join(lines)


@tool
async def reindex_codebase(
    path: Annotated[str, "Repository root to reindex"] = ".",
    history_depth: Annotated[
        int, "Number of recent commits covered by the git diff"
    ] = 1,
    full: Annotated[bool, "Index every tracked file instead of the git diff"] = False,
    resume: Annotated[bool, "Resume an interrupted run from cached checkpoints"] = True,
    runtime: Annotated[ToolRuntime | None, InjectedToolArg] = None,
) -> str:
    """Reindex a codebase through OriaHS using a git-aware diff.

    Indexes changed, unstaged and untracked files in parallel batches, removes
    documents for git-deleted files, streams ``tool_progress`` frames and
    resumes an interrupted run from a cached checkpoint.
    """
    settings = get_settings()
    mcp_config = get_mcp_config()
    started = time.monotonic()

    if not settings.reindex_codebase_enabled:
        increment_mcp_call(_TOOL_NAME, "degraded", mcp_config.server_url)
        emit_mcp_span(
            tool_name=_TOOL_NAME,
            server_url=mcp_config.server_url,
            status="degraded",
            source="kill_switch",
        )
        return ORIAHS_FALLBACK_MESSAGE

    if not path.strip():
        raise ToolException("Path cannot be empty")
    if history_depth < 1:
        raise ToolException("history_depth must be at least 1")

    try:
        root = validate_path(path)
    except ToolException as exc:
        raise ToolException(f"Invalid path: {exc}") from exc
    if not root.is_dir():
        raise ToolException(f"Path is not a directory: {path}")

    with MCPMetricsContext(_TOOL_NAME, mcp_config.server_url) as mcp_context:
        files, deleted_paths, head = await asyncio.to_thread(
            _collect_files, root, history_depth, full
        )

        checkpoint: ReindexState | None = None
        done: list[str] = []
        if resume and settings.reindex_resume_enabled and head and not full:
            checkpoint = await load_state(root, head, history_depth)
            if checkpoint is not None:
                done = list(checkpoint.done)
                done_set = set(done)
                files = [file for file in files if str(file) not in done_set]

        total = len(files) + len(done)
        _emit_progress(
            f"Found {total} files to index" + (" (resuming)" if done else ""),
            len(done) / total if total else 1.0,
            partial=True,
        )

        try:
            mcp_client = get_mcp_client()
            is_healthy = await mcp_client.health_check()
            set_mcp_server_health(mcp_config.server_url, is_healthy)
            if not is_healthy:
                increment_mcp_connection_error(
                    mcp_config.server_url, "health_check_failed"
                )
                raise ToolException("OriaHS MCP server is not available")
        except ToolException:
            raise
        except Exception as exc:
            increment_mcp_connection_error(mcp_config.server_url, "server_unavailable")
            raise ToolException(
                f"Reindex unavailable: {exc}. Please check OriaHS server availability."
            ) from exc

        indexed = 0
        failed = 0
        errors: list[str] = []
        batch_size = settings.reindex_batch_size
        processed = len(done)

        for start in range(0, len(files), batch_size):
            batch = files[start : start + batch_size]
            outcomes = await asyncio.gather(
                *(_index_file(mcp_client, file) for file in batch),
                return_exceptions=True,
            )
            for file, outcome in zip(batch, outcomes, strict=False):
                if isinstance(outcome, BaseException):
                    failed += 1
                    errors.append(f"{file}: {outcome}")
                    continue
                statuses = outcome if isinstance(outcome, list) else [outcome]
                if any(
                    isinstance(item, dict) and item.get("status") == "error"
                    for item in statuses
                ):
                    failed += 1
                    errors.append(f"{file}: indexing reported an error")
                else:
                    indexed += 1
                done.append(str(file))

            processed += len(batch)
            _emit_progress(
                f"Indexed {processed}/{total} files",
                processed / total if total else 1.0,
                partial=True,
            )
            if head:
                await save_state(
                    root, head, history_depth, done=done, next_index=processed
                )

        deleted = 0
        for file in deleted_paths:
            try:
                doc_ids = await get_doc_ids(file)
                client = get_oriahs_client()
                for doc_id in doc_ids:
                    if await client.delete(doc_id):
                        deleted += 1
                await forget_doc_ids(file)
            except Exception as exc:  # noqa: BLE001 - cleanup is best-effort
                logger.warning("could not delete indexed %s: %s", file, exc)
                errors.append(f"{file}: {exc}")

        if head:
            await clear_state(root, head, history_depth)
        _emit_progress(
            f"Done. Indexed {processed}/{total} files",
            1.0,
            partial=False,
        )

        resumed = len(checkpoint.done) if checkpoint else 0
        summary = _format_summary(
            indexed=indexed,
            skipped=resumed,
            failed=failed,
            deleted=deleted,
            total=total,
            errors=errors,
        )
        injection_check = check_injection(summary, source=_TOOL_NAME)
        has_injection = bool(injection_check and injection_warning in injection_check)
        if has_injection:
            summary += f"\n{injection_check}"
        result = sanitize_untrusted(
            summary,
            source=_TOOL_NAME,
            session_id=session_id_from_config(getattr(runtime, "config", None)),
        )

        mcp_context.status = "success"
        latency_ms = (time.monotonic() - started) * 1000
        observe_mcp_latency(_TOOL_NAME, mcp_config.server_url, latency_ms)
        emit_mcp_span(
            tool_name=_TOOL_NAME,
            server_url=mcp_config.server_url,
            status="success",
            latency_ms=latency_ms,
            has_injection=has_injection,
            reindex_files=total,
            reindex_indexed=indexed,
            reindex_failed=failed,
            reindex_deleted=deleted,
            reindex_full=full,
            reindex_head=head,
            reindex_resumed=resumed,
        )
        return result
