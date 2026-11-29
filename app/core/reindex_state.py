"""Resume checkpoints for git-aware full reindex (P-05).

A reindex walks a potentially large file list; an interrupted run must not
start from zero. Checkpoints are JSON blobs in the shared tool cache
(:mod:`app.core.cache`), so Redis is used when configured while the in-memory
backend keeps local/dev runs working.

Unlike read-result caching, a checkpoint is deliberately **not** registered
for per-path invalidation — an edit to one file must not drop the progress of
an entire reindex. Every helper is best-effort: a broken or disabled cache
never fails the reindex itself.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from app.core.cache import build_cache_key, get_cache
from app.core.config import get_settings

logger = logging.getLogger(__name__)

_CACHE_TOOL = "reindex_codebase"


@dataclass
class ReindexState:
    """A resumable reindex checkpoint."""

    head: str
    done: list[str] = field(default_factory=list)
    next_index: int = 0


def _state_key(root: str | Path, head: str, depth: int) -> str:
    """Return a stable cache key for one repository snapshot and diff depth."""
    normalized = os.path.normcase(str(Path(root).expanduser().resolve()))
    return build_cache_key(
        _CACHE_TOOL, {"root": normalized, "head": head, "depth": depth}, None
    )


async def load_state(root: str | Path, head: str, depth: int) -> ReindexState | None:
    """Load a checkpoint for ``root`` at ``head`` (``None`` on miss/error)."""
    try:
        raw = await get_cache().get(_state_key(root, head, depth))
    except Exception as exc:  # noqa: BLE001 - cache is best-effort
        logger.warning("could not read reindex checkpoint: %s", exc)
        return None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict) or parsed.get("head") != head:
        return None
    done = parsed.get("done")
    if not isinstance(done, list):
        return None
    next_index = parsed.get("next_index", 0)
    if not isinstance(next_index, int) or next_index < 0:
        next_index = 0
    return ReindexState(
        head=head,
        done=[item for item in done if isinstance(item, str) and item],
        next_index=next_index,
    )


async def save_state(
    root: str | Path, head: str, depth: int, *, done: list[str], next_index: int
) -> None:
    """Persist progress after a batch (never registered for path invalidation)."""
    payload = json.dumps(
        {"head": head, "done": done, "next_index": next_index},
        ensure_ascii=False,
    )
    try:
        await get_cache().set(
            _state_key(root, head, depth),
            payload,
            ttl=get_settings().reindex_state_cache_ttl_s,
        )
    except Exception as exc:  # noqa: BLE001 - cache is best-effort
        logger.warning("could not save reindex checkpoint: %s", exc)


async def clear_state(root: str | Path, head: str, depth: int) -> None:
    """Drop a checkpoint after a successful full reindex."""
    try:
        await get_cache().set(_state_key(root, head, depth), "", ttl=1)
    except Exception as exc:  # noqa: BLE001 - cache is best-effort
        logger.warning("could not clear reindex checkpoint: %s", exc)
