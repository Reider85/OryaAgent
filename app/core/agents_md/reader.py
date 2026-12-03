"""Safe reader for AGENTS.md sources (P-27).

Reads are size-capped and never raise: truncation and confinement failures
are reported in :class:`~app.core.agents_md.models.ReadResult`. The cache is
keyed by mtime, so an edit is picked up on the next turn (hot reload).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os

from app.core.agents_md.confinement import ConfinementError, ensure_within_root
from app.core.agents_md.models import ReaderOptions, ReadResult, SourceRef
from app.core.cache import build_cache_key, get_cache


def _empty(error: str) -> ReadResult:
    return ReadResult(
        content="", size=0, hash="", truncated=False, mtime=0.0, error=error
    )


def _read_sync(ref: SourceRef, opts: ReaderOptions) -> ReadResult:
    try:
        path = ensure_within_root(ref.path, None if ref.trusted else ref.root)
        stat = os.stat(path)
        size = int(stat.st_size)
        with path.open("rb") as handle:
            data = handle.read(opts.max_per_file_bytes)
    except (ConfinementError, OSError) as exc:
        return _empty(f"read_source: {ref.path}: {exc}")

    content = data.decode("utf-8", errors="replace")
    return ReadResult(
        content=content,
        size=size,
        hash=hashlib.sha1(data).hexdigest(),
        truncated=size > len(data),
        mtime=float(stat.st_mtime),
    )


async def read_source(ref: SourceRef, opts: ReaderOptions) -> ReadResult:
    """Read one source, applying confinement, budgets and mtime-keyed cache."""
    cache = get_cache() if opts.cache_enabled else None
    key: str | None = None
    if cache is not None:
        try:
            stat = await asyncio.to_thread(os.stat, ref.path)
            key = build_cache_key(
                "agents_md", {"path": str(ref.path)}, stat.st_mtime_ns
            )
            cached = await cache.get(key)
            if cached is not None:
                payload = json.loads(cached)
                return ReadResult(
                    content=str(payload.get("content", "")),
                    size=int(payload.get("size", 0)),
                    hash=str(payload.get("hash", "")),
                    truncated=bool(payload.get("truncated", False)),
                    mtime=float(payload.get("mtime", stat.st_mtime)),
                )
        except (OSError, ValueError, TypeError):
            key = None

    result = await asyncio.to_thread(_read_sync, ref, opts)
    if key is not None and result.error is None and cache is not None:
        payload = {
            "content": result.content,
            "size": result.size,
            "hash": result.hash,
            "truncated": result.truncated,
            "mtime": result.mtime,
        }
        try:
            await cache.set(key, json.dumps(payload), path=str(ref.path))
        except (OSError, ValueError, TypeError):
            pass
    return result


__all__ = ["read_source"]
