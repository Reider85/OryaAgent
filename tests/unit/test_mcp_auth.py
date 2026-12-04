"""P-29: MCP OAuth token storage, redaction and trace-aware HTTP client."""

from __future__ import annotations

import asyncio
import json
import os
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.client.auth import OAuthClientProvider

from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, set_turn_trace
from app.mcp.auth import (
    EnvFileTokenStorage,
    _LoopbackCallback,
    build_mcp_http_client_factory,
    build_oauth_auth,
    scrub,
)
from app.mcp.bridge import reset_mcp_tools
from app.mcp.mcp_client_v2 import reset_mcp_client_factory
from app.mcp.registry import (
    MCPAuthSpec,
    MCPRegistryError,
    MCPServerSpec,
    load_registry,
    reset_mcp_registry,
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/settings and all MCP caches (P-29)."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("MCP_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    set_turn_trace(None)
    clear_span_buffer()
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()
    yield
    set_turn_trace(None)
    clear_span_buffer()
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()


def _oauth_spec(**kwargs: Any) -> MCPServerSpec:
    auth = MCPAuthSpec(mode="oauth", **kwargs)
    return MCPServerSpec(name="remote", url="https://mcp.example.com/mcp", auth=auth)


def test_registry_accepts_env_refs_and_refuses_literal_secrets(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("ORYA_OAUTH_ID", "client-123")
    monkeypatch.setenv("ORYA_OAUTH_SECRET", "top-secret-value")
    payload = {
        "mcpServers": {
            "remote": {
                "url": "https://mcp.example.com/mcp",
                "auth": {
                    "mode": "oauth",
                    "client_id": "${ORYA_OAUTH_ID}",
                    "client_secret": "${ORYA_OAUTH_SECRET}",
                },
            }
        }
    }
    (tmp_path / "mcp.json").write_text(json.dumps(payload), encoding="utf-8")
    spec = load_registry()[0]
    assert spec.auth is not None
    assert spec.auth.client_id is not None
    assert spec.auth.client_id.get_secret_value() == "client-123"
    assert "top-secret-value" not in repr(spec)

    payload["mcpServers"]["remote"]["auth"]["client_secret"] = "literal-secret"
    (tmp_path / "mcp.json").write_text(json.dumps(payload), encoding="utf-8")
    reset_mcp_registry()
    with pytest.raises(MCPRegistryError, match=r"\$\{VAR\}"):
        load_registry()


async def test_oauth_requires_http_transport(tmp_path: Path):
    with pytest.raises(ValueError, match="OAuth requires an HTTP url"):
        MCPServerSpec(name="stdio", command="python", auth=MCPAuthSpec(mode="oauth"))


async def test_token_storage_roundtrip_and_redaction(tmp_path: Path):
    store_path = tmp_path / "tokens.json"
    spec = _oauth_spec(
        client_id="client-123",
        access_token="access-1234",
        refresh_token="refresh-1234",
        token_store=str(store_path),
    )
    assert spec.auth is not None
    storage = EnvFileTokenStorage(spec.auth, store_path)
    tokens = await storage.get_tokens()
    assert tokens is not None
    assert tokens.access_token == "access-1234"
    client = await storage.get_client_info()
    assert client is not None
    assert client.client_id == "client-123"

    from mcp.shared.auth import OAuthToken

    await storage.set_tokens(OAuthToken(access_token="new-access", token_type="Bearer"))
    assert (await storage.get_tokens()).access_token == "new-access"
    assert "new-access" in store_path.read_text(encoding="utf-8")
    assert "new-access" in storage.secret_values()
    assert scrub("failed with new-access", storage.secret_values()) == (
        "failed with [REDACTED]"
    )


async def test_build_oauth_auth_returns_none_for_stdio_and_kill_switch(
    monkeypatch: pytest.MonkeyPatch,
):
    stdio = MCPServerSpec(name="local", command="python", args=[])
    assert build_oauth_auth(stdio) is None
    assert build_oauth_auth(MCPServerSpec(name="plain", url="https://x/mcp")) is None

    monkeypatch.setenv("ORYA_MCP_OAUTH_ENABLED", "false")
    clear_settings_cache()
    assert build_oauth_auth(_oauth_spec(client_id="id")) is None


async def test_build_oauth_auth_builds_sdk_provider(tmp_path: Path):
    spec = _oauth_spec(
        client_id="client-123",
        access_token="access-1234",
        token_store=str(tmp_path / "tokens.json"),
        redirect_port=18765,
    )
    provider = build_oauth_auth(spec)
    assert isinstance(provider, OAuthClientProvider)
    assert [str(uri) for uri in provider.context.client_metadata.redirect_uris] == [  # type: ignore[attr-defined]
        "http://127.0.0.1:18765/callback"
    ]


async def test_http_client_factory_injects_trace_headers(
    monkeypatch: pytest.MonkeyPatch,
):
    seen: dict[str, str] = {}

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        async def handler(request: httpx.Request) -> httpx.Response:
            seen.update({key.lower(): value for key, value in request.headers.items()})
            return httpx.Response(200)

        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            headers=kwargs.get("headers"),
            auth=kwargs.get("auth"),
        )

    monkeypatch.setattr("app.mcp.auth.create_mcp_http_client", factory)
    trace = "a" * 32
    set_turn_trace(trace)
    client = build_mcp_http_client_factory()()
    response = await client.get("https://mcp.example.com/mcp")
    assert response.status_code == 200
    assert seen["mcp-trace-id"] == trace
    assert seen["traceparent"].startswith(f"00-{trace}-")


async def test_http_client_factory_respects_kill_switch(
    monkeypatch: pytest.MonkeyPatch,
):
    seen: dict[str, str] = {}

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        async def handler(request: httpx.Request) -> httpx.Response:
            seen.update({key.lower(): value for key, value in request.headers.items()})
            return httpx.Response(200)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.mcp.auth.create_mcp_http_client", factory)
    monkeypatch.setenv("ORYA_MCP_TRACE_PROPAGATION_ENABLED", "false")
    clear_settings_cache()
    set_turn_trace("b" * 32)
    client = build_mcp_http_client_factory()()
    await client.get("https://mcp.example.com/mcp")
    assert "MCP-Trace-Id" not in seen


async def test_loopback_callback_captures_code_and_state():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    handler = _LoopbackCallback(port)
    task = asyncio.create_task(handler())
    await asyncio.sleep(0.05)
    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"http://127.0.0.1:{port}/callback?code=abc&state=xyz"
        )
    assert response.status_code == 200
    assert await task == ("abc", "xyz")
