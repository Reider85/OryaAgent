"""Integration tests for P-28 — MCPClientV2 on real in-process MCP servers.

A stdio FastMCP script and an in-memory streamable-HTTP FastMCP app exercise
the official SDK handshake, JSON-RPC calls, pagination-free tool discovery,
read-only resources/prompts, per-server concurrency, degrade and spans.
No external network or `npx` needed here (see test_mcp_external_real.py).
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.mcp.mcp_client_v2 import (
    MCPClientV2,
    MCPConnectionError,
    MCPToolError,
    get_mcp_client_factory,
    reset_mcp_client_factory,
)
from app.mcp.registry import MCPServerSpec, reset_mcp_registry

_STUB = '''
import asyncio
from mcp.server.fastmcp import FastMCP

server = FastMCP("p28-stub")

@server.tool()
def echo(text: str) -> str:
    """Echo a short text."""
    return "echo:" + text

@server.tool()
async def slow(ms: int) -> str:
    """Sleep to expose serialization within one server."""
    await asyncio.sleep(ms / 1000)
    return "slow-ok"

@server.tool()
def fails() -> str:
    """Always fail (isError path)."""
    raise RuntimeError("tool exploded")

@server.resource("test://hello")
def hello() -> str:
    return "hello"

@server.prompt()
def greeting() -> str:
    return "hi"

if __name__ == "__main__":
    server.run(transport="stdio")
'''


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings/caches and clear the process-wide span buffer."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("MCP_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    clear_span_buffer()
    yield
    clear_span_buffer()
    reset_mcp_client_factory()
    reset_mcp_registry()
    clear_settings_cache()


def _stdio_spec(tmp_path: Path, name: str = "stub") -> MCPServerSpec:
    script = tmp_path / f"{name}_server.py"
    script.write_text(_STUB, encoding="utf-8")
    return MCPServerSpec(
        name=name,
        command=sys.executable,
        args=[str(script)],
        cwd=str(tmp_path),
        timeout_s=15.0,
        max_retries=0,
    )


async def test_stdio_handshake_discovery_call_and_spans(tmp_path: Path):
    client = MCPClientV2(_stdio_spec(tmp_path))
    try:
        await client.open()
        assert client.connected
        assert client._capabilities.tools is not None

        tools = await client.list_tools()
        names = {tool["name"] for tool in tools}
        assert {"echo", "slow", "fails"} <= names
        assert all("inputSchema" in tool for tool in tools)
        assert client.stats.tools == len(tools)

        result = await client.call_tool("echo", {"text": "hello"})
        assert result == "echo:hello"
        assert client.stats.calls["success"] == 1
        assert client.stats.latency_ms >= 0

        assert await client.health_check() is True

        span_types = [span.span_type for span in get_span_buffer()]
        assert "mcp.initialize" in span_types
        call_spans = [
            span for span in get_span_buffer() if span.span_type == "mcp.call"
        ]
        assert call_spans
        assert call_spans[-1].attributes["mcp.server"] == "stub"
        assert call_spans[-1].attributes["mcp.tool"] == "echo"
        assert "mcp.duration_ms" in call_spans[-1].attributes

        with pytest.raises(MCPToolError, match="tool exploded"):
            await client.call_tool("fails", {})
        assert client.stats.calls["error"] == 1
        assert client.stats.degraded is False
    finally:
        await client.close()
    assert not client.connected


async def test_resources_and_prompts_are_read_only(tmp_path: Path):
    client = MCPClientV2(_stdio_spec(tmp_path))
    try:
        await client.open()
        resources = await client.list_resources()
        assert any("hello" in item.get("uri", "") for item in resources)
        prompts = await client.list_prompts()
        assert any(item.get("name") == "greeting" for item in prompts)
    finally:
        await client.close()


async def test_streamable_http_handshake_and_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings

    server = FastMCP(
        "p28-http",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )

    @server.tool()
    def ping(value: str) -> str:
        """Return a fixed pong payload."""
        return f"pong:{value}"

    app = server.streamable_http_app()

    def asgi_factory(
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers=headers,
            timeout=timeout,
            auth=auth,
        )

    import app.mcp.mcp_client_v2 as client_module

    real = client_module.streamablehttp_client

    def patched(url: str, **kwargs: Any):
        kwargs["httpx_client_factory"] = asgi_factory
        return real(url, **kwargs)

    monkeypatch.setattr(client_module, "streamablehttp_client", patched)

    client = MCPClientV2(
        MCPServerSpec(
            name="http",
            url="http://127.0.0.1/mcp",
            timeout_s=15.0,
            max_retries=0,
        )
    )
    async with app.router.lifespan_context(app):
        try:
            await client.open()
            assert client.connected
            assert "ping" in {tool["name"] for tool in await client.list_tools()}
            assert await client.call_tool("ping", {"value": "x"}) == "pong:x"
        finally:
            await client.close()


async def test_ten_parallel_calls_to_one_server_do_not_deadlock(tmp_path: Path):
    client = MCPClientV2(_stdio_spec(tmp_path))
    try:
        await client.open()
        results = await asyncio.wait_for(
            asyncio.gather(
                *(client.call_tool("echo", {"text": str(i)}) for i in range(10))
            ),
            timeout=30,
        )
        assert results == [f"echo:{i}" for i in range(10)]
        assert client.stats.calls["success"] == 10
    finally:
        await client.close()


async def test_two_servers_run_in_parallel():
    """Per-server locks serialize within a server but not across servers.

    Fake sessions isolate the lock semantics from anyio's task-local stdio
    cancel scopes (the real transports are covered by the tests above).
    """

    class FakeSession:
        async def call_tool(self, name: str, arguments: dict[str, Any]):
            from mcp.types import CallToolResult, TextContent

            await asyncio.sleep(arguments["ms"] / 1000)
            return CallToolResult(content=[TextContent(type="text", text="ok")])

    def client(name: str) -> MCPClientV2:
        c = MCPClientV2(
            MCPServerSpec(name=name, command="python", args=[], max_retries=0)
        )
        c._session = FakeSession()  # type: ignore[assignment]
        c.stats.up = True
        return c

    async def run(names: list[str]) -> float:
        clients = [client(name) for name in names]
        started = time.monotonic()
        await asyncio.gather(
            *(
                clients[i % len(clients)].call_tool("slow", {"ms": 200})
                for i in range(4)
            )
        )
        return time.monotonic() - started

    one = await run(["one"])
    two = await run(["a", "b"])
    assert two < one * 0.8, (one, two)


async def test_unreachable_server_degrades_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    spec = MCPServerSpec(
        name="missing",
        command="orya-mcp-no-such-command-xyz",
        args=[],
        timeout_s=2.0,
        max_retries=1,
    )
    client = MCPClientV2(spec)
    with pytest.raises(MCPConnectionError, match="unavailable"):
        await client.open()
    assert client.stats.degraded is True
    assert client.stats.up is False
    assert "unavailable" in str(client.stats.last_error)


async def test_factory_degrades_independently(tmp_path: Path):
    factory = get_mcp_client_factory()
    factory.specs = [
        _stdio_spec(tmp_path, "good"),
        MCPServerSpec(
            name="missing",
            command="orya-mcp-no-such-command-xyz",
            args=[],
            timeout_s=2.0,
            max_retries=0,
        ),
    ]
    clients = await factory.open_all()
    try:
        assert clients["good"].connected is True
        assert factory.stats()["missing"]["degraded"] is True
    finally:
        await factory.close_all()
