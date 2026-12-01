"""P-19: W3C trace propagation across the MCP boundary."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache
from app.core.observability.propagation import (
    extract_trace_headers,
    inbound_trace_context,
    inject_trace_headers,
)
from app.core.observability.spans import (
    active_span_context,
    clear_span_buffer,
    get_span_buffer,
    new_trace_id,
    peek_active_span_id,
    set_turn_trace,
    timed_span,
)
from app.mcp.client import MCPClient, MCPClientConfig

_TRACEPARENT_RE = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings and trace context (no repo .env / leaked ContextVar)."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("OTEL_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    set_turn_trace(None)
    clear_span_buffer()
    yield
    set_turn_trace(None)
    clear_span_buffer()
    clear_settings_cache()


def test_inject_is_noop_outside_a_turn():
    assert inject_trace_headers() == {}


def test_inject_w3c_traceparent_and_mcp_headers():
    trace_id = new_trace_id()
    parent = "a" * 16
    set_turn_trace(trace_id)
    with active_span_context(parent):
        headers = inject_trace_headers()

    assert _TRACEPARENT_RE.match(headers["traceparent"])
    assert headers["MCP-Trace-Id"] == trace_id
    assert headers["MCP-Parent-Span-Id"] == parent
    assert len(headers["MCP-Span-Id"]) == 16
    assert headers["MCP-Span-Id"] != parent
    assert headers["traceparent"].split("-")[1] == trace_id
    assert headers["traceparent"].split("-")[2] == headers["MCP-Span-Id"]


def test_inject_without_active_span_has_no_parent_header():
    set_turn_trace(new_trace_id())
    headers = inject_trace_headers()
    assert "MCP-Parent-Span-Id" not in headers
    assert "traceparent" in headers


def test_extract_roundtrip_binds_turn_trace():
    set_turn_trace(new_trace_id())
    with active_span_context("b" * 16):
        headers = inject_trace_headers()
    set_turn_trace(None)

    assert extract_trace_headers(headers) == headers["MCP-Trace-Id"]
    from app.core.observability.spans import current_turn_trace_id

    assert current_turn_trace_id() == headers["MCP-Trace-Id"]


def test_extract_ignores_missing_or_malformed_traceparent():
    assert extract_trace_headers({}) is None
    assert extract_trace_headers({"traceparent": "garbage"}) is None


def test_inbound_context_restores_trace_and_binds_mcp_span():
    set_turn_trace(new_trace_id())
    with active_span_context("c" * 16):
        headers = inject_trace_headers()
    set_turn_trace(None)

    with inbound_trace_context(headers) as trace_id:
        from app.core.observability.spans import current_turn_trace_id

        assert trace_id == headers["MCP-Trace-Id"]
        assert current_turn_trace_id() == trace_id
        assert peek_active_span_id() == headers["MCP-Span-Id"]
    from app.core.observability.spans import current_turn_trace_id

    assert current_turn_trace_id() is None
    assert peek_active_span_id() is None


def test_kill_switch_disables_injection(monkeypatch: pytest.MonkeyPatch):
    set_turn_trace(new_trace_id())
    monkeypatch.setenv("ORYA_MCP_TRACE_PROPAGATION_ENABLED", "false")
    clear_settings_cache()
    assert inject_trace_headers() == {}
    clear_settings_cache()


def test_timed_span_exposes_its_id_as_active_span():
    with timed_span(span_type="test.span", name="test:span", attributes={}):
        current = peek_active_span_id()
        assert current is not None
    assert peek_active_span_id() is None
    assert get_span_buffer()[-1].span_id == current


class _FakeResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"content": []}


class _FakeHTTP:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    async def post(self, path: str, **kwargs) -> _FakeResponse:
        self.kwargs = kwargs
        return _FakeResponse()


async def test_mcp_client_call_tool_injects_headers():
    client = MCPClient(MCPClientConfig())
    fake = _FakeHTTP()
    client._http_client = fake  # type: ignore[assignment]
    trace_id = new_trace_id()
    set_turn_trace(trace_id)

    result = await client.call_tool("hybrid_search", {"query": "x"})

    assert result == []
    sent = fake.kwargs["headers"]
    assert sent["MCP-Trace-Id"] == trace_id
    assert _TRACEPARENT_RE.match(sent["traceparent"])
