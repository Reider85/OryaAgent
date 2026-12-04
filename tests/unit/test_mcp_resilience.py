"""P-29: circuit breaker, retry classification and size caps."""

from __future__ import annotations

import httpx
import pytest

from app.mcp.mcp_client_v2 import MCPToolError
from app.mcp.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    cap_payload,
    cap_tools,
    is_retryable,
    retry_call,
)


def test_breaker_opens_after_five_consecutive_failures():
    now = [0.0]
    breaker = CircuitBreaker(failure_threshold=5, open_s=60.0, clock=lambda: now[0])
    for _ in range(4):
        breaker.record_failure()
        assert breaker.state == "closed"
    breaker.record_failure()
    assert breaker.state == "open"
    assert breaker.as_dict()["consecutive_failures"] == 5
    assert breaker.as_dict()["retry_after_s"] == 60.0


async def test_breaker_fails_fast_then_probes_once_after_timeout():
    now = [0.0]
    breaker = CircuitBreaker(failure_threshold=2, open_s=60.0, clock=lambda: now[0])
    breaker.record_failure()
    breaker.record_failure()
    with pytest.raises(CircuitOpenError):
        await breaker.before_call()
    now[0] = 59.0
    with pytest.raises(CircuitOpenError):
        await breaker.before_call()
    now[0] = 61.0
    await breaker.before_call()
    assert breaker.state == "half_open"
    with pytest.raises(CircuitOpenError):
        await breaker.before_call()
    breaker.record_success()
    assert breaker.state == "closed"
    assert breaker.consecutive_failures == 0


async def test_breaker_half_open_failure_reopens():
    now = [0.0]
    breaker = CircuitBreaker(failure_threshold=1, open_s=10.0, clock=lambda: now[0])
    breaker.record_failure()
    now[0] = 11.0
    await breaker.before_call()
    breaker.record_failure()
    assert breaker.state == "open"
    assert breaker.as_dict()["retry_after_s"] == 10.0


def test_retryable_classification():
    request = httpx.Request("POST", "http://localhost/mcp")
    assert is_retryable(TimeoutError())
    assert is_retryable(httpx.ConnectError("down"))
    assert is_retryable(
        httpx.HTTPStatusError("boom", request=request, response=httpx.Response(503))
    )
    assert not is_retryable(
        httpx.HTTPStatusError("bad", request=request, response=httpx.Response(404))
    )
    assert not is_retryable(MCPToolError("isError=true"))
    assert not is_retryable(ValueError("bad input"))


async def test_retry_call_retries_only_transient_errors():
    calls: list[int] = []
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    async def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError()
        return "ok"

    seen: list[int] = []
    result = await retry_call(flaky, attempts=3, sleep=sleep, on_attempt=seen.append)
    assert result == "ok"
    assert len(calls) == 3
    assert delays == [0.2, 0.4]
    assert seen == [1, 2, 3]


async def test_retry_call_never_replays_domain_errors():
    calls: list[int] = []

    async def domain_error() -> None:
        calls.append(1)
        raise MCPToolError("isError=true")

    with pytest.raises(MCPToolError):
        await retry_call(domain_error, attempts=3)
    assert len(calls) == 1


def test_payload_cap_truncates_and_reports_original_size():
    text = "x" * 100
    kept, truncated, size = cap_payload(text, 32)
    assert truncated is True
    assert size == 100
    assert len(kept.encode("utf-8")) <= 32
    assert "[TRUNCATED:MCP_PAYLOAD_LIMIT]" in kept
    assert cap_payload("small", 32) == ("small", False, 5)


def test_tool_count_cap():
    tools = [{"name": str(i)} for i in range(10)]
    kept, capped = cap_tools(tools, 5)
    assert len(kept) == 5
    assert capped is True
    assert cap_tools(tools, 10) == (tools, False)
