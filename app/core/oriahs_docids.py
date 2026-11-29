"""OriaHS ``path → doc_id`` cache seam (P-04).

Indexing returns one ``doc_id`` per stored document (several for AST-aware
chunks), and delete-after-rm needs to map a deleted file back to those ids.
The mapping lives in the shared tool cache (``app/core/cache.py``) so Redis is
used when configured while the in-memory backend keeps local/dev runs working.

Every helper is best-effort: a broken or disabled cache must never fail
indexing or deletion. Cache keys are registered for per-path invalidation, so
forgetting a path also drops stale read/search results for that file.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path

from app.core.cache import build_cache_key, get_cache
from app.core.config import get_settings

logger = logging.getLogger(__name__)

_CACHE_TOOL = "oriahs_docids"


def _normalized_path(path: str | Path) -> str:
    """Resolve and case-normalize ``path`` for a stable cache identity."""
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def _key_and_path(path: str | Path) -> tuple[str, str]:
    """Return ``(cache_key, normalized_path)`` for a file path."""
    normalized = _normalized_path(path)
    return build_cache_key(_CACHE_TOOL, {"path": normalized}, None), normalized


async def remember_doc_ids(path: str | Path, doc_ids: Iterable[str | None]) -> None:
    """Store the ``doc_id`` list produced by indexing ``path`` (P-04)."""
    ids = [str(doc_id) for doc_id in doc_ids if doc_id]
    if not ids:
        return
    key, normalized = _key_and_path(path)
    try:
        await get_cache().set(
            key,
            json.dumps(ids),
            ttl=get_settings().oriahs_docid_cache_ttl_s,
            path=normalized,
        )
    except Exception as exc:  # noqa: BLE001 - cache is best-effort
        logger.warning("could not remember OriaHS doc ids for %s: %s", path, exc)


async def get_doc_ids(path: str | Path) -> list[str]:
    """Return cached ``doc_id`` values for ``path`` (empty on miss/error)."""
    key, _ = _key_and_path(path)
    try:
        raw = await get_cache().get(key)
    except Exception as exc:  # noqa: BLE001 - cache is best-effort
        logger.warning("could not read OriaHS doc ids for %s: %s", path, exc)
        return []
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, str) and item]


async def forget_doc_ids(path: str | Path) -> None:
    """Drop the ``doc_id`` mapping (and cached reads) for ``path`` (P-04)."""
    key, normalized = _key_and_path(path)
    cache = get_cache()
    try:
        invalidate = getattr(cache, "invalidate", None)
        if callable(invalidate):
            await invalidate(normalized)
        else:
            await cache.set(key, "[]", ttl=1)
    except Exception as exc:  # noqa: BLE001 - cache is best-effort
        logger.warning("could not forget OriaHS doc ids for %s: %s", path, exc)
