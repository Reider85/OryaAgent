"""Chaos engineering fault-injection harness (P-12).

Four deterministic faults are injected at existing resilience seams:
``oriahs_down``, ``postgres_down``, ``llm_delay`` and ``redis_full``. The
harness is inert unless ``ORYA_CHAOS_ENABLED=true`` *and* a fault is active,
so dev/tests/UI behave exactly as before. Every injected fault is recorded
as a ``chaos.injection`` span and an ``orya_chaos_injection_total`` counter —
never surfaced to the user as an error banner.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum

from app.core.config import get_settings
from app.core.observability.metrics import get_metric_collector
from app.core.observability.spans import emit_span

logger = logging.getLogger(__name__)


class ChaosFault(StrEnum):
    """Supported fault-injection targets (P-12)."""

    ORIAHS_DOWN = "oriahs_down"
    POSTGRES_DOWN = "postgres_down"
    LLM_DELAY = "llm_delay"
    REDIS_FULL = "redis_full"


@dataclass
class _Activation:
    """Remaining injection budget and the configured delay for one fault."""

    remaining: int | None
    delay_seconds: float = 0.0


_lock = threading.RLock()
_activations: dict[ChaosFault, _Activation] = {}
_counts: dict[str, int] = {fault.value: 0 for fault in ChaosFault}
_settings_seen = False


def _coerce(fault: ChaosFault | str) -> ChaosFault:
    """Normalise a fault name, rejecting typos at the call site."""
    return ChaosFault(fault)


def activate(
    fault: ChaosFault | str,
    *,
    count: int | None = None,
    delay_seconds: float | None = None,
) -> None:
    """Activate ``fault`` until it fired ``count`` times (``None`` = forever).

    ``delay_seconds`` is used by the async ``llm_delay`` injection; other
    faults ignore it. Activating an already-active fault replaces its config.
    """
    target = _coerce(fault)
    if count is not None and count < 1:
        raise ValueError("chaos count must be >= 1")
    if delay_seconds is not None and delay_seconds < 0:
        raise ValueError("chaos delay must be >= 0")
    with _lock:
        _activations[target] = _Activation(
            remaining=count,
            delay_seconds=float(delay_seconds or 0.0),
        )
    logger.warning(
        "chaos fault activated: %s (count=%s, delay=%ss)",
        target.value,
        count,
        delay_seconds,
    )


def deactivate(fault: ChaosFault | str) -> None:
    """Stop injecting ``fault`` (safe when it is already inactive)."""
    with _lock:
        _activations.pop(_coerce(fault), None)


def clear() -> None:
    """Deactivate every fault; counters are kept for the CI postcondition."""
    with _lock:
        _activations.clear()


def reset_harness() -> None:
    """Full test/startup reset: activations, counters and env parsing state."""
    global _settings_seen
    with _lock:
        _activations.clear()
        for fault in ChaosFault:
            _counts[fault.value] = 0
        _settings_seen = False


def active_faults() -> tuple[str, ...]:
    """Names of currently active faults (sorted for stable assertions)."""
    with _lock:
        return tuple(sorted(fault.value for fault in _activations))


def stats() -> dict[str, int]:
    """Snapshot of per-fault injection counts (including zero entries)."""
    with _lock:
        return dict(_counts)


def activate_from_settings() -> tuple[str, ...]:
    """Apply ``ORYA_CHAOS_FAULTS`` once (called from the FastAPI lifespan).

    Unknown names are skipped with a warning: a typo must not take the app
    down. Idempotent, and a no-op while the kill-switch is off.
    """
    global _settings_seen
    settings = get_settings()
    if _settings_seen:
        return active_faults()
    _settings_seen = True
    if not settings.chaos_enabled:
        return active_faults()
    raw = getattr(settings, "chaos_faults", "")
    for name in str(raw).replace(";", ",").split(","):
        name = name.strip()
        if not name:
            continue
        try:
            fault = _coerce(name)
        except ValueError:
            logger.warning("ignoring unknown chaos fault: %s", name)
            continue
        activate(
            fault,
            delay_seconds=settings.chaos_llm_delay_seconds
            if fault is ChaosFault.LLM_DELAY
            else 0.0,
        )
    return active_faults()


def _claim(fault: ChaosFault | str, effect: str) -> float | None:
    """Consume one injection from ``fault``; ``None`` means no injection."""
    activate_from_settings()
    target = _coerce(fault)
    if not get_settings().chaos_enabled:
        return None
    with _lock:
        activation = _activations.get(target)
        if activation is None:
            return None
        if activation.remaining is not None:
            if activation.remaining < 1:
                _activations.pop(target, None)
                return None
            activation.remaining -= 1
            if activation.remaining == 0:
                _activations.pop(target, None)
        delay = activation.delay_seconds
        _counts[target.value] = _counts.get(target.value, 0) + 1
    try:
        get_metric_collector().counter_inc(
            "orya_chaos_injection_total", {"fault": target.value}
        )
        emit_span(
            span_type="chaos.injection",
            name=f"chaos.injection:{target.value}",
            attributes={"chaos.fault": target.value, "chaos.effect": effect},
        )
    except Exception:  # pragma: no cover - observability must never inject errors
        logger.debug("chaos observability failed", exc_info=True)
    return delay


def maybe_fail(
    fault: ChaosFault | str,
    exception: type[Exception],
    message: str,
) -> bool:
    """Raise ``exception`` once when ``fault`` is active.

    Returns ``False`` (no injection) so callers can use it as a cheap guard.
    Never raises anything other than the caller-supplied exception, and only
    when the kill-switch and an active fault both allow it.
    """
    if _claim(fault, "raise") is None:
        return False
    raise exception(message)


async def maybe_delay(
    fault: ChaosFault | str,
    seconds: float | None = None,
) -> bool:
    """Sleep for the configured (or overridden) delay when ``fault`` is active."""
    configured = _claim(fault, "delay")
    if configured is None:
        return False
    delay = configured if seconds is None else seconds
    if delay > 0:
        await asyncio.sleep(delay)
    return True


@contextmanager
def chaos_scope(
    *faults: ChaosFault | str,
    count: int | None = None,
    delay_seconds: float | None = None,
) -> Iterator[None]:
    """Activate ``faults`` for the duration of the block, then deactivate them."""
    targets = tuple(_coerce(fault) for fault in faults)
    for target in targets:
        activate(target, count=count, delay_seconds=delay_seconds)
    try:
        yield
    finally:
        for target in targets:
            deactivate(target)
