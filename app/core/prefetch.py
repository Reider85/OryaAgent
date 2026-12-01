"""Speculative pre-fetcher (P-16): warm the read cache from the LLM stream.

The spec (``analytics/old/BACKLOG5.md:1096-1158``) asks for a rule-based
prefetcher that watches ``astream_events`` for a partial ``read`` tool call
and starts the read before the model finishes emitting the call. The result
is written through the real M-21 tool cache seam, so the tool node's later
``read`` call is served from cache and the turn sees no extra latency.

PROD priority postulate: prefetch is detached work. It never blocks the
stream, never pre-fetches anything but ``read``, never surfaces an error to
the user, and caps concurrency at ``prefetch_max_concurrent`` (default 5).
Every degradation is silent in the UI and visible as ``prefetch.degraded``
span attributes plus ``orya_prefetch_*`` counters.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from langchain_core.tools import ToolException

from app.core.config import get_settings
from app.core.observability.spans import emit_span, timed_span
from app.tools._validators import validate_path
from app.tools.read import read

logger = logging.getLogger(__name__)

#: Max characters of partial tool-call args buffered per call (DoS guard).
MAX_ARGS_CHARS = 65536

_hits = 0
_misses = 0
_skips: Counter[str] = Counter()
_edit_reuses = 0


def get_prefetch_stats() -> dict[str, Any]:
    """Process-local counters consumed by the Prometheus renderer."""
    return {
        "hits": _hits,
        "misses": _misses,
        "skips": dict(_skips),
        "edit_reuses": _edit_reuses,
    }


def reset_prefetch_stats() -> None:
    """Drop all counters (tests / explicit reset)."""
    global _hits, _misses, _edit_reuses
    _hits = 0
    _misses = 0
    _edit_reuses = 0
    _skips.clear()


def _count_hit() -> None:
    global _hits
    _hits += 1


def _count_miss() -> None:
    global _misses
    _misses += 1


def _count_skip(reason: str) -> None:
    _skips[reason] += 1


def _count_edit_reuse() -> None:
    global _edit_reuses
    _edit_reuses += 1


def _path_digest(path: str) -> str:
    """Non-PII span label for a prefetched path."""
    return hashlib.sha256(path.encode("utf-8", errors="replace")).hexdigest()[:12]


def _arg_path(args: Any) -> str | None:
    """Extract a ``path`` string from a tool-call args mapping."""
    if not isinstance(args, dict):
        return None
    value = args.get("path")
    return value if isinstance(value, str) and value else None


@dataclass
class _PartialCall:
    """Accumulated partial name/args of one streamed tool call."""

    name: str = ""
    args: str = ""
    scheduled: bool = False
    truncated: bool = False
    fields: dict[str, Any] = field(default_factory=dict)

    def add(self, chunk: Any) -> None:
        name = (
            chunk.get("name")
            if isinstance(chunk, dict)
            else getattr(chunk, "name", None)
        )
        raw_args = (
            chunk.get("args")
            if isinstance(chunk, dict)
            else getattr(chunk, "args", None)
        )
        if isinstance(name, str):
            self.name += name
        if isinstance(raw_args, str) and not self.truncated:
            if len(self.args) + len(raw_args) > MAX_ARGS_CHARS:
                self.truncated = True
                self.args = ""
            else:
                self.args += raw_args
        elif isinstance(raw_args, dict) and not self.truncated:
            self.fields.update(raw_args)

    def parsed_args(self) -> dict[str, Any] | None:
        if self.truncated:
            return None
        parsed: dict[str, Any] = dict(self.fields)
        if self.args:
            try:
                value = json.loads(self.args)
            except (TypeError, ValueError):
                return parsed or None
            if isinstance(value, dict):
                parsed.update(value)
        return parsed or None


class SpeculativePrefetcher:
    """Watch chat-model streams and warm the read cache in detached tasks."""

    def __init__(self, *, max_concurrent: int = 5) -> None:
        self.max_concurrent = max(1, max_concurrent)
        self.semaphore = asyncio.Semaphore(self.max_concurrent)
        self._inflight = 0
        self._pending: set[asyncio.Task[Any]] = set()

    async def stream_with_prefetch(
        self, graph: Any, payload: Any, config: dict[str, Any]
    ) -> AsyncIterator[Any]:
        """Yield ``graph.astream_events`` events, observing them on the fly.

        The kill-switch is read per stream, so tests and operators can flip
        it without rebuilding the graph. No prefetch work is awaited here:
        the consumer keeps receiving tokens while a detached task warms the
        cache.
        """
        if not get_settings().prefetch_enabled:
            async for event in graph.astream_events(payload, config, version="v2"):
                yield event
            return

        calls: dict[Any, _PartialCall] = {}
        scheduled: dict[str, int] = {}
        consumed: set[str] = set()
        try:
            async for event in graph.astream_events(payload, config, version="v2"):
                self._observe(event, calls, scheduled, consumed)
                yield event
        finally:
            for path in scheduled:
                if path not in consumed:
                    _count_miss()

    def _observe(
        self,
        event: Any,
        calls: dict[Any, _PartialCall],
        scheduled: dict[str, int],
        consumed: set[str],
    ) -> None:
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        data = event.get("data") or {}
        if kind == "on_chat_model_stream":
            chunk = data.get("chunk")
            chunks = getattr(chunk, "tool_call_chunks", None) or []
            for tool_chunk in chunks:
                self._observe_chunk(tool_chunk, calls, scheduled)
        elif kind == "on_tool_end" and event.get("name") == "read":
            path = _arg_path(data.get("input"))
            if path in scheduled:
                consumed.add(path)
                output = data.get("output")
                metadata = getattr(output, "metadata", None)
                from_cache = isinstance(metadata, dict) and bool(
                    metadata.get("from_cache")
                )
                if from_cache:
                    _count_hit()
                else:
                    _count_miss()

    def _observe_chunk(
        self, tool_chunk: Any, calls: dict[Any, _PartialCall], scheduled: dict[str, int]
    ) -> None:
        index = tool_chunk.get("index") if isinstance(tool_chunk, dict) else None
        call_id = tool_chunk.get("id") if isinstance(tool_chunk, dict) else None
        key = index if index is not None else (call_id or 0)
        call = calls.setdefault(key, _PartialCall())
        call.add(tool_chunk)
        name = call.name.strip().lower()
        args = call.parsed_args()
        if args is None:
            return
        path = _arg_path(args)
        if not path:
            return
        if name == "read":
            if not call.scheduled:
                call.scheduled = True
                scheduled[path] = scheduled.get(path, 0) + 1
                self._schedule(path)
        elif name == "edit" and path in scheduled:
            _count_edit_reuse()
            emit_span(
                span_type="prefetch.read",
                name="prefetch.reuse:edit",
                attributes={
                    "prefetch.path_sha256": _path_digest(path),
                    "prefetch.edit_reuse": "true",
                },
            )

    def _schedule(self, path: str) -> None:
        if self._inflight >= self.max_concurrent:
            _count_skip("overload")
            self._emit_degraded(path, "overload")
            return
        self._inflight += 1
        try:
            task = asyncio.create_task(self._prefetch_read(path))
        except RuntimeError:
            self._inflight -= 1
            _count_skip("no_loop")
            self._emit_degraded(path, "no_loop")
            return
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _prefetch_read(self, path: str) -> None:
        digest = _path_digest(path)
        async with self.semaphore:
            try:
                validate_path(path)
                with timed_span(
                    span_type="prefetch.read",
                    name="prefetch.read",
                    attributes={
                        "prefetch.path_sha256": digest,
                        "prefetch.degraded": "false",
                    },
                ):
                    await read.ainvoke({"path": path})
            except (ToolException, OSError, ValueError, TypeError) as exc:
                _count_skip("read_error")
                self._emit_degraded(path, "read_error")
                logger.debug("prefetch read degraded for %s: %s", digest, exc)
            except Exception as exc:  # prefetch must never break the turn
                _count_skip("read_error")
                self._emit_degraded(path, "read_error")
                logger.warning("prefetch read failed for %s: %s", digest, exc)
            finally:
                self._inflight -= 1

    @staticmethod
    def _emit_degraded(path: str, reason: str) -> None:
        emit_span(
            span_type="prefetch.read",
            name="prefetch.read:skipped",
            attributes={
                "prefetch.path_sha256": _path_digest(path),
                "prefetch.degraded": "true",
                "prefetch.reason": reason,
            },
        )


_prefetcher: SpeculativePrefetcher | None = None


def get_prefetcher() -> SpeculativePrefetcher:
    """Cached entry point (one semaphore and task set per process)."""
    global _prefetcher
    if _prefetcher is None:
        _prefetcher = SpeculativePrefetcher(
            max_concurrent=get_settings().prefetch_max_concurrent
        )
    return _prefetcher


def set_prefetcher(value: SpeculativePrefetcher | None) -> None:
    """Replace the singleton (``None`` resets) — used by tests."""
    global _prefetcher
    _prefetcher = value
