"""MCP resilience primitives: circuit breaker, retries and size caps (P-29).

One :class:`CircuitBreaker` per external server: five consecutive failures
open it for 60 seconds, after which a single half-open probe decides whether
the server recovers. Retries are limited to network failures - an
``isError=true`` tool result is a domain error and is never replayed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx

DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_OPEN_SECONDS = 60.0
DEFAULT_TOOL_TIMEOUT_S = 30.0
DEFAULT_CALL_ATTEMPTS = 2
DEFAULT_MAX_PAYLOAD_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_TOOLS_PER_SERVER = 200
RETRY_BASE_DELAY_S = 0.2

_TRUNCATION_MARKER = "\n[TRUNCATED:MCP_PAYLOAD_LIMIT]"
_T = TypeVar("_T")

_RETRYABLE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    asyncio.TimeoutError,
    ConnectionError,
    OSError,
    httpx.TimeoutException,
    httpx.TransportError,
)


class CircuitOpenError(RuntimeError):
    """Server breaker is open: the call must fail fast (P-29)."""


class CircuitBreaker:
    """Per-server fail-fast breaker with a single half-open probe."""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        open_s: float = DEFAULT_OPEN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.open_s = max(0.0, open_s)
        self._clock = clock
        self.state = "closed"
        self.consecutive_failures = 0
        self.opened_at: float | None = None
        self._probe_in_flight = False

    async def before_call(self) -> None:
        """Admit one call, or raise :class:`CircuitOpenError` fail-fast."""
        if self.state == "closed":
            return
        now = self._clock()
        if self.state == "open" and self.opened_at is not None:
            if now - self.opened_at < self.open_s:
                raise CircuitOpenError(
                    f"MCP circuit is open (retry in {self.open_s:.0f}s)"
                )
            self.state = "half_open"
        if self._probe_in_flight:
            raise CircuitOpenError("MCP circuit is probing (half-open)")
        self._probe_in_flight = True

    def record_failure(self) -> None:
        """Count one consecutive failure; open the breaker at the threshold."""
        self.consecutive_failures += 1
        self._probe_in_flight = False
        if self.state == "half_open" or (
            self.state == "closed"
            and self.consecutive_failures >= self.failure_threshold
        ):
            self.state = "open"
            self.opened_at = self._clock()

    def record_success(self) -> None:
        """Close the breaker and clear the failure streak."""
        self.state = "closed"
        self.consecutive_failures = 0
        self.opened_at = None
        self._probe_in_flight = False

    def as_dict(self) -> dict[str, Any]:
        """Snapshot for /health, /metrics and span attributes."""
        remaining = 0.0
        if self.state == "open" and self.opened_at is not None:
            remaining = max(0.0, self.open_s - (self._clock() - self.opened_at))
        return {
            "state": self.state,
            "consecutive_failures": self.consecutive_failures,
            "retry_after_s": round(remaining, 2),
        }


def is_retryable(exc: BaseException) -> bool:
    """True only for transient network/timeout/5xx failures (P-29)."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _RETRYABLE_EXCEPTIONS):
            return True
        if isinstance(current, httpx.HTTPStatusError):
            if current.response.status_code >= 500:
                return True
            return False
        current = current.__cause__ or current.__context__
    return False


async def retry_call(
    operation: Callable[[], Awaitable[_T]],
    *,
    attempts: int = DEFAULT_CALL_ATTEMPTS,
    base_delay_s: float = RETRY_BASE_DELAY_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_attempt: Callable[[int], None] | None = None,
) -> _T:
    """Run ``operation`` with bounded retries for transient errors only."""
    total = max(1, attempts)
    for attempt in range(1, total + 1):
        if on_attempt is not None:
            on_attempt(attempt)
        try:
            return await operation()
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt >= total or not is_retryable(exc):
                raise
            await sleep(base_delay_s * (2 ** (attempt - 1)))
    raise AssertionError("unreachable")


def cap_payload(
    text: str, limit: int = DEFAULT_MAX_PAYLOAD_BYTES
) -> tuple[str, bool, int]:
    """Truncate an oversized tool result; return text, flag and original size."""
    raw = text.encode("utf-8", errors="replace")
    size = len(raw)
    if size <= limit:
        return text, False, size
    keep = max(0, limit - len(_TRUNCATION_MARKER.encode("utf-8")))
    kept = raw[:keep].decode("utf-8", errors="ignore")
    return kept + _TRUNCATION_MARKER, True, size


def cap_tools(
    tools: list[dict[str, Any]], limit: int = DEFAULT_MAX_TOOLS_PER_SERVER
) -> tuple[list[dict[str, Any]], bool]:
    """Bound a tool listing; return the kept prefix and an overflow flag."""
    if len(tools) <= limit:
        return tools, False
    return tools[:limit], True
