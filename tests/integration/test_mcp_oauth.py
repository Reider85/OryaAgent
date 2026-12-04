"""OAuth 2.1 + PKCE against a local stub authorization server (P-29).

The stub publishes RFC 9728 protected-resource metadata and RFC 8414
authorization-server metadata, issues tokens and guards the MCP endpoint.
The official SDK provider drives discovery, PKCE, callback and token
exchange over an in-process ASGI transport - no browser and no network.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import app.mcp.auth as auth_module
from app.core.config import clear_settings_cache
from app.mcp.auth import build_oauth_auth
from app.mcp.bridge import reset_mcp_tools
from app.mcp.mcp_client_v2 import reset_mcp_client_factory
from app.mcp.registry import MCPAuthSpec, MCPServerSpec, reset_mcp_registry

_BASE = "http://127.0.0.1"
_ACCESS = "stub-access-token"
_TOKEN_REQUESTS: list[dict[str, list[str]]] = []
_UNAUTHORIZED: list[bool] = []


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    """Sandbox env/settings and MCP caches; token files stay in tmp_path."""
    import os

    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("MCP_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_MCP_OAUTH_TOKEN_STORE", str(tmp_path / "mcp_tokens.json"))
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()
    _TOKEN_REQUESTS.clear()
    _UNAUTHORIZED.clear()
    yield
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()
    _TOKEN_REQUESTS.clear()
    _UNAUTHORIZED.clear()


def _stub_app() -> Starlette:
    async def protected_resource(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "resource": f"{_BASE}/mcp",
                "authorization_servers": [_BASE],
                "scopes_supported": ["read"],
            }
        )

    async def authorization_server(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "issuer": _BASE,
                "authorization_endpoint": f"{_BASE}/authorize",
                "token_endpoint": f"{_BASE}/token",
                "registration_endpoint": f"{_BASE}/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "scopes_supported": ["read"],
            }
        )

    async def token(request: Request) -> JSONResponse:
        form = parse_qs((await request.body()).decode("utf-8"))
        _TOKEN_REQUESTS.append(form)
        assert "code_verifier" in form
        return JSONResponse(
            {
                "access_token": _ACCESS,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "read",
                "refresh_token": "stub-refresh-token",
            }
        )

    async def resource(request: Request) -> JSONResponse:
        if request.headers.get("Authorization") != f"Bearer {_ACCESS}":
            _UNAUTHORIZED.append(True)
            metadata = f"{_BASE}/.well-known/oauth-protected-resource"
            return JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'},
            )
        return JSONResponse({"ok": True, "tool": "whoami"})

    return Starlette(
        routes=[
            Route("/.well-known/oauth-protected-resource", protected_resource),
            Route("/.well-known/oauth-authorization-server", authorization_server),
            Route("/token", token, methods=["POST"]),
            Route("/mcp", resource, methods=["POST"]),
        ]
    )


async def test_http_oauth_pkce_handshake_and_authorized_call(
    monkeypatch: pytest.MonkeyPatch,
):
    """401 -> RFC 9728 discovery -> PKCE authorization -> token -> call."""
    app = _stub_app()
    spec = MCPServerSpec(
        name="oauth",
        url=f"{_BASE}/mcp",
        auth=MCPAuthSpec(
            mode="oauth",
            client_id="stub-client",
            scopes="read",
            redirect_port=18766,
        ),
        timeout_s=5.0,
    )
    captured: dict[str, str] = {}

    async def redirect(url: str) -> None:
        captured["url"] = url

    async def callback() -> tuple[str, str | None]:
        query = parse_qs(urlsplit(captured["url"]).query)
        return "stub-code", query["state"][0]

    provider = build_oauth_auth(
        spec, redirect_handler=redirect, callback_handler=callback
    )
    assert provider is not None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), auth=provider, base_url=_BASE
    ) as client:
        response = await client.post(f"{_BASE}/mcp")

    assert _UNAUTHORIZED
    assert response.status_code == 200
    assert response.json() == {"ok": True, "tool": "whoami"}
    query = parse_qs(urlsplit(captured["url"]).query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["stub-client"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"]
    assert _TOKEN_REQUESTS[0]["code_verifier"]
    assert _TOKEN_REQUESTS[0]["grant_type"] == ["authorization_code"]


async def test_oauth_kill_switch_skips_provider(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_MCP_OAUTH_ENABLED", "false")
    clear_settings_cache()
    spec = MCPServerSpec(
        name="off",
        url=f"{_BASE}/mcp",
        auth=MCPAuthSpec(mode="oauth", client_id="stub-client"),
    )
    assert build_oauth_auth(spec) is None
    assert auth_module.build_oauth_auth(spec) is None
