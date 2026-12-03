"""Context Epoch (P-09) — epoch-scoped invalidation of the context cache.

The stable part of the system prompt (ADR-0007 zones A/B) is cached under a
key that includes the current epoch. An epoch changes only at a turn
boundary, when one of its inputs changes:

* prompt version (``ORYA_CONTEXT_EPOCH_PROMPT_VERSION``, the P-07 variant,
  and the code-level ``PROMPT_SCHEMA_VERSION``);
* tool signatures (new MCP tools / removed tools);
* active skills (name, version, active flag);
* L0 memory / PROJECT.md mtimes.

When the fingerprint changes the manager bumps the generation, drops the
cached prefixes registered for that thread and stamps ``context.epoch*`` /
``llm.call.cache_hit`` on the turn's ``llm.call`` spans. State lives in the
tool-cache seam (Redis or MemoryCache) with a process-local fallback; cache
failures never break a turn.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage, SystemMessage

from app.core.cache import CacheLike, get_cache
from app.core.config import get_settings
from app.core.memory import FILES, get_md_store
from app.core.prompt import (
    PROMPT_SCHEMA_VERSION,
    build_stable_prefix,
    dynamic_context_block,
)
from app.core.tools import get_tools

logger = logging.getLogger(__name__)

#: Redis/memory key for the per-thread epoch state.
EPOCH_CACHE_PREFIX = "orya:context_epoch"

#: Synthetic path used with ``CacheLike.set(path=...)`` so a single
#: ``cache.invalidate(path)`` drops every prefix cached for that thread.
PREFIX_INDEX_PREFIX = "orya:epoch"

#: Prefix-cache key namespace (shared with A-19 ``prompt_cache.py``).
PROMPT_CACHE_PREFIX = "orya:prompt_cache:prefix_hash"

#: Epoch state is cheap; keep it for a day so an idle session resumes cheaply.
EPOCH_TTL_SECONDS = 24 * 3600

_REASON_BY_COMPONENT = (
    ("prompt", "prompt_version"),
    ("tools", "tools"),
    ("skills", "skills"),
    ("memory", "memory"),
)


@dataclass(frozen=True)
class ContextEpoch:
    """One immutable epoch of a thread's stable context."""

    thread_id: str
    generation: int
    fingerprint: str
    reason: str
    components: dict[str, Any]
    created_at: float = 0.0

    @property
    def id(self) -> str:
        """Short, stable, human-readable epoch identifier."""
        return f"{self.generation:06d}-{self.fingerprint[:12]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "thread_id": self.thread_id,
            "generation": self.generation,
            "fingerprint": self.fingerprint,
            "reason": self.reason,
            "components": self.components,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ContextEpoch:
        return cls(
            thread_id=str(raw.get("thread_id") or ""),
            generation=int(raw.get("generation") or 0),
            fingerprint=str(raw.get("fingerprint") or ""),
            reason=str(raw.get("reason") or "initial"),
            components=dict(raw.get("components") or {}),
            created_at=float(raw.get("created_at") or 0.0),
        )


@dataclass(frozen=True)
class TurnEpoch:
    """Resolved epoch plus the stable prefix cached for the current turn."""

    epoch: ContextEpoch
    stable_prefix: str
    cache_key: str
    cache_hit: bool

    def prompt_fn(self, state: Any, tools: Sequence[Any] | None) -> list[BaseMessage]:
        """Sync ``system_prompt_fn`` seam used by the graph (no I/O)."""
        del state, tools  # the stable prefix was built before the graph run
        return [
            SystemMessage(content=self.stable_prefix + "\n\n" + dynamic_context_block())
        ]


def epoch_fingerprint(components: dict[str, Any]) -> str:
    """Stable hash of the epoch's inputs."""
    payload = json.dumps(components, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def prompt_prefix_key(prefix: str, provider: str, model: str, epoch_id: str) -> str:
    """Cache key for a stable prefix within one epoch."""
    payload = json.dumps(
        {"prefix": prefix, "provider": provider, "model": model, "epoch": epoch_id},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"{PROMPT_CACHE_PREFIX}:{digest}"


def epoch_index_path(thread_id: str) -> str:
    """Synthetic cache path registering all prefixes of ``thread_id``."""
    return f"{PREFIX_INDEX_PREFIX}:{thread_id}"


def _change_reason(old: dict[str, Any], new: dict[str, Any]) -> str:
    """Human-readable reason for an epoch bump (first changed component)."""
    if not old:
        return "initial"
    for component, reason in _REASON_BY_COMPONENT:
        if old.get(component) != new.get(component):
            return reason
    return "manual"


async def epoch_components(
    *,
    tools: Sequence[Any] | None = None,
    prompt_version: str | None = None,
    memory_dir: Path | None = None,
) -> dict[str, Any]:
    """Collect the fingerprint inputs; every source degrades to a sentinel."""
    settings = get_settings()

    selected_tools = get_tools() if tools is None else tools
    tool_signatures: list[dict[str, Any]] = []
    for tool in selected_tools:
        tool_signatures.append(
            {
                "name": getattr(tool, "name", ""),
                "description": getattr(tool, "description", ""),
                "args": getattr(tool, "args", {}),
            }
        )

    skill_signatures: list[dict[str, Any]] = []
    try:
        from app.core.skills import get_skill_registry

        registry = await get_skill_registry()
        skill_signatures = [
            {
                "name": skill.name,
                "version": skill.version,
                "active": bool(skill.is_active),
            }
            for skill in registry.list_skills()
        ]
    except Exception as exc:  # noqa: BLE001 - skills are optional at runtime
        logger.debug("epoch skill signature skipped: %s", exc)

    store = get_md_store(memory_dir)
    memory_signatures: dict[str, list[float | int]] = {}
    for name in FILES:
        path = store.memory_dir / name
        try:
            stat = path.stat()
            memory_signatures[name] = [stat.st_mtime_ns, stat.st_size]
        except OSError:
            memory_signatures[name] = []
    project = store.memory_dir / "PROJECT.md"
    try:
        stat = project.stat()
        memory_signatures["project"] = [stat.st_mtime_ns, stat.st_size]
    except OSError:
        memory_signatures["project"] = []

    agents_md_signatures: list[list[Any]] = []
    try:
        from app.core.agents_md.api import agents_md_signatures as collect_agents_md

        agents_md_signatures = await collect_agents_md()
    except Exception as exc:
        logger.debug("epoch agents.md signature skipped: %s", exc)

    return {
        "prompt": {
            "schema": PROMPT_SCHEMA_VERSION,
            "configured": settings.context_epoch_prompt_version,
            "variant": prompt_version or "",
        },
        "tools": sorted(tool_signatures, key=lambda item: str(item["name"])),
        "skills": sorted(skill_signatures, key=lambda item: str(item["name"])),
        "memory": memory_signatures,
        "agents_md": agents_md_signatures,
    }


class ContextEpochManager:
    """Resolve, persist and bump the epoch of each thread."""

    def __init__(self, cache: CacheLike | None = None) -> None:
        self.cache = cache
        self._local: dict[str, dict[str, Any]] = {}
        self._epochs_total: Counter[str] = Counter()
        self._hits = 0
        self._misses = 0

    def _backend(self) -> CacheLike:
        return self.cache or get_cache()

    def _state_key(self, thread_id: str) -> str:
        return f"{EPOCH_CACHE_PREFIX}:{thread_id}"

    async def _read(self, thread_id: str) -> dict[str, Any] | None:
        try:
            raw = await self._backend().get(self._state_key(thread_id))
            if raw:
                state = json.loads(raw)
                if isinstance(state, dict):
                    return state
        except Exception as exc:  # noqa: BLE001 - fail-open
            logger.debug("epoch state read failed (%s); using local state", exc)
        return self._local.get(thread_id)

    async def _write(self, thread_id: str, epoch: ContextEpoch) -> None:
        self._local[thread_id] = epoch.to_dict()
        try:
            await self._backend().set(
                self._state_key(thread_id),
                json.dumps(epoch.to_dict(), sort_keys=True, default=str),
                ttl=EPOCH_TTL_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - fail-open
            logger.debug("epoch state write failed (%s); kept local state", exc)

    async def invalidate_prefixes(self, thread_id: str) -> None:
        """Drop every cached stable prefix of ``thread_id`` (best-effort)."""
        invalidate = getattr(self._backend(), "invalidate", None)
        if not callable(invalidate):
            return
        try:
            await invalidate(epoch_index_path(thread_id))
        except Exception as exc:  # noqa: BLE001 - fail-open
            logger.debug("epoch prefix invalidation failed (%s)", exc)

    async def ensure(
        self, thread_id: str, components: dict[str, Any]
    ) -> tuple[ContextEpoch, bool]:
        """Return ``(epoch, changed)``; bump when the fingerprint differs."""
        fingerprint = epoch_fingerprint(components)
        state = await self._read(thread_id)
        if state and state.get("fingerprint") == fingerprint:
            return ContextEpoch.from_dict(state), False

        old = dict(state.get("components") or {}) if state else {}
        epoch = ContextEpoch(
            thread_id=thread_id,
            generation=int(state.get("generation") or 0) + 1 if state else 1,
            fingerprint=fingerprint,
            reason=_change_reason(old, components),
            components=components,
            created_at=time.time(),
        )
        await self.invalidate_prefixes(thread_id)
        await self._write(thread_id, epoch)
        self._epochs_total[epoch.reason] += 1
        return epoch, True

    async def invalidate(self, thread_id: str, *, reason: str = "manual") -> None:
        """Force a new epoch for ``thread_id`` (memory/tool hooks)."""
        state = await self._read(thread_id)
        components = dict(state.get("components") or {}) if state else {}
        await self.invalidate_prefixes(thread_id)
        epoch = ContextEpoch(
            thread_id=thread_id,
            generation=int(state.get("generation") or 0) + 1 if state else 1,
            fingerprint=epoch_fingerprint(components),
            reason=reason,
            components=components,
            created_at=time.time(),
        )
        await self._write(thread_id, epoch)
        self._epochs_total[reason] += 1

    def record_hit(self) -> None:
        self._hits += 1

    def record_miss(self) -> None:
        self._misses += 1

    def get_stats(self) -> dict[str, Any]:
        return {
            "epochs_total": dict(self._epochs_total),
            "cache_hits": self._hits,
            "cache_misses": self._misses,
            "active_epochs": len(self._local),
        }

    def reset_stats(self) -> None:
        self._epochs_total.clear()
        self._hits = 0
        self._misses = 0


_epoch_manager: ContextEpochManager | None = None


def get_epoch_manager() -> ContextEpochManager:
    """Process-wide epoch manager (lazily bound to the active cache backend)."""
    global _epoch_manager
    if _epoch_manager is None:
        _epoch_manager = ContextEpochManager()
    return _epoch_manager


def reset_epoch_manager() -> None:
    """Drop the global manager and its counters (tests / cache reset)."""
    global _epoch_manager
    _epoch_manager = None


async def prepare_turn_epoch(
    *,
    thread_id: str,
    tools: Sequence[Any] | None = None,
    prompt_version: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    memory_dir: Path | None = None,
    manager: ContextEpochManager | None = None,
) -> TurnEpoch:
    """Resolve the epoch and cache the stable prompt prefix before a turn."""
    settings = get_settings()
    mgr = manager or get_epoch_manager()
    if not settings.context_epoch_enabled:
        prefix = build_stable_prefix(tools, memory_dir)
        return TurnEpoch(
            epoch=ContextEpoch(thread_id, 0, "", "disabled", {}),
            stable_prefix=prefix,
            cache_key="",
            cache_hit=False,
        )

    components = await epoch_components(
        tools=tools, prompt_version=prompt_version, memory_dir=memory_dir
    )
    epoch, _ = await mgr.ensure(thread_id, components)
    selected_tools = list(tools) if tools is not None else get_tools()
    stable = build_stable_prefix(selected_tools, memory_dir)
    key = prompt_prefix_key(stable, provider or "", model or "", epoch.id)

    cached: str | None = None
    try:
        cached = await mgr._backend().get(key)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.debug("epoch prefix read failed (%s); treating as miss", exc)
    if cached is None:
        try:
            await mgr._backend().set(
                key,
                stable,
                ttl=settings.llm_prompt_cache_ttl,
                path=epoch_index_path(thread_id),
            )
        except Exception as exc:  # noqa: BLE001 - fail-open
            logger.debug("epoch prefix write failed (%s)", exc)
        mgr.record_miss()
    else:
        stable = cached
        mgr.record_hit()

    return TurnEpoch(
        epoch=epoch, stable_prefix=stable, cache_key=key, cache_hit=cached is not None
    )


_epoch_span_attrs: ContextVar[dict[str, Any] | None] = ContextVar(
    "orya_epoch_span_attrs", default=None
)
_turn_epoch: ContextVar[TurnEpoch | None] = ContextVar("orya_turn_epoch", default=None)


@contextmanager
def epoch_span_context(
    epoch: ContextEpoch | TurnEpoch, *, cache_hit: bool | None = None
) -> Iterator[None]:
    """Bind the turn's epoch for prompt assembly and ``llm.call`` spans."""
    current = epoch.epoch if isinstance(epoch, TurnEpoch) else epoch
    attrs: dict[str, Any] = {
        "context.epoch": current.id,
        "context.epoch_reason": current.reason,
        "context.epoch_generation": current.generation,
    }
    if isinstance(epoch, TurnEpoch) or cache_hit is not None:
        attrs["llm.call.cache_hit"] = bool(
            epoch.cache_hit if isinstance(epoch, TurnEpoch) else cache_hit
        )
    span_token = _epoch_span_attrs.set(attrs)
    turn_token = _turn_epoch.set(epoch if isinstance(epoch, TurnEpoch) else None)
    try:
        yield
    finally:
        _epoch_span_attrs.reset(span_token)
        _turn_epoch.reset(turn_token)


def peek_epoch_attrs() -> dict[str, Any] | None:
    """Attributes staged for the current turn by :func:`epoch_span_context`."""
    return _epoch_span_attrs.get()


def peek_turn_epoch() -> TurnEpoch | None:
    """The epoch bound to the current turn (used by ``build_system_prompt``)."""
    return _turn_epoch.get()


def get_epoch_stats() -> dict[str, Any]:
    """Process-local counters rendered by ``/metrics``."""
    return get_epoch_manager().get_stats()


def reset_epoch_stats() -> None:
    """Drop counters for tests/restarts."""
    get_epoch_manager().reset_stats()
