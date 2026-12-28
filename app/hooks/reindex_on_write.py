"""Post-write reindex hook (P-02) - debounced OriaHS indexing after edits.

BACKLOG4 P-02 replaces the old ``reindex_on_write`` stub with real indexing:
a successful ``write``/``edit`` schedules one ``oriahs_index`` call per file.
Several writes to the same file inside the debounce window collapse into a
single call. Scheduling is fire-and-forget: it never blocks the tool node and
an indexing failure never fails the write that triggered it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

from app.core.config import get_settings
from app.core.hooks import HookContext, HookResult, post_tool_hook
from app.core.oriahs_client import _INDEXABLE_SUFFIXES
from app.core.workspace import current_workspace

logger = logging.getLogger(__name__)

_pending_lock = threading.Lock()
_pending: dict[str, asyncio.Task] = {}


def _is_indexable(path: str) -> bool:
    """Only source/config files are worth sending to OriaHS (P-02)."""
    return Path(path).suffix.lower() in _INDEXABLE_SUFFIXES


async def _debounced_reindex(path: str, delay_s: float) -> None:
    """Wait out the debounce window, then index once; swallow every failure."""
    try:
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        from app.tools.oriahs_index import oriahs_index  # noqa: PLC0415

        await oriahs_index.ainvoke({"path": path})
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - a reindex must never fail a write
        logger.warning("Automatic reindex failed for %s: %s", path, exc)
    finally:
        with _pending_lock:
            if _pending.get(path) is asyncio.current_task():
                _pending.pop(path, None)


async def schedule_reindex(path: str) -> None:
    """Schedule (or reschedule) a debounced reindex for ``path``."""
    settings = get_settings()
    if not settings.oriahs_index_enabled or not _is_indexable(path):
        return

    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        # Tool args may be relative to the session workspace; resolving them
        # against the API process cwd indexed the wrong project.
        candidate = current_workspace() / candidate
    resolved = str(candidate.resolve())
    with _pending_lock:
        previous = _pending.pop(resolved, None)
        if previous is not None and not previous.done():
            previous.cancel()
        task = asyncio.create_task(
            _debounced_reindex(resolved, settings.oriahs_index_debounce_s)
        )
        _pending[resolved] = task


async def _schedule_from_hook(context: HookContext, result: HookResult) -> HookResult:
    """Schedule indexing of a just-written file; keep the tool result intact."""
    path = context.tool_args.get("path")
    if isinstance(path, str) and path.strip():
        try:
            await schedule_reindex(path)
        except Exception as exc:  # noqa: BLE001 - hooks stay best-effort
            logger.warning("Could not schedule reindex for %s: %s", path, exc)
    return result


@post_tool_hook("write")
async def reindex_after_write(context: HookContext, result: HookResult) -> HookResult:
    """P-02 post-write hook for ``write``."""
    return await _schedule_from_hook(context, result)


@post_tool_hook("edit")
async def reindex_after_edit(context: HookContext, result: HookResult) -> HookResult:
    """P-02 post-write hook for ``edit``."""
    return await _schedule_from_hook(context, result)
