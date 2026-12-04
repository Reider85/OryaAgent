"""OAuth 2.1 and HTTP trace injection for external MCP servers (P-29).

Uses the official ``mcp`` SDK provider (authorization code + PKCE, RFC 9728
protected-resource discovery and refresh tokens). Tokens live only in env
references from the registry or in a local file with restrictive permissions:
they are never logged, stamped on spans or returned in tool results. Stdio
servers need no credentials and are left untouched.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

import httpx
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)

from app.core.config import get_settings
from app.core.observability.propagation import inject_trace_headers
from app.mcp.registry import MCPAuthSpec, MCPServerSpec

logger = logging.getLogger(__name__)

_REDACTED = "[REDACTED]"


def _secret(value: Any) -> str | None:
    if value is None:
        return None
    text = (
        value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
    )
    return text or None


def scrub(text: str, secrets_to_hide: list[str | None]) -> str:
    """Replace known credentials in an error string before it is stored."""
    cleaned = text
    for value in secrets_to_hide:
        if value and len(value) >= 4:
            cleaned = cleaned.replace(value, _REDACTED)
    return cleaned[:500]


class EnvFileTokenStorage(TokenStorage):
    """TokenStorage over registry env values and an optional local JSON file."""

    def __init__(self, auth: MCPAuthSpec, path: Path | None = None) -> None:
        self._auth = auth
        self._path = path
        self._tokens: OAuthToken | None = None
        self._client: OAuthClientInformationFull | None = None

    def _values(self) -> dict[str, Any]:
        if not self._path or not self._path.exists():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.debug("MCP OAuth token file is unreadable", exc_info=True)
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save(self, values: dict[str, Any]) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(values, ensure_ascii=False).encode("utf-8")
            fd = os.open(str(self._path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            os.chmod(str(self._path), 0o600)
        except OSError:
            logger.debug("MCP OAuth token file is not writable", exc_info=True)

    async def get_tokens(self) -> OAuthToken | None:
        """Return stored tokens, preferring a refreshed in-memory copy."""
        if self._tokens is not None:
            return self._tokens
        values = self._values()
        access = _secret(self._auth.access_token) or values.get("access_token")
        if not access:
            return None
        self._tokens = OAuthToken(
            access_token=str(access),
            token_type="Bearer",
            expires_in=values.get("expires_in"),
            scope=values.get("scope") or _secret(self._auth.scopes),
            refresh_token=values.get("refresh_token")
            or _secret(self._auth.refresh_token),
        )
        return self._tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        """Persist refreshed tokens (values never appear in logs)."""
        self._tokens = tokens
        values = self._values()
        values.update(
            {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "expires_in": tokens.expires_in,
                "scope": tokens.scope,
            }
        )
        self._save(values)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        """Return client registration, seeded from the registry when present."""
        if self._client is not None:
            return self._client
        values = self._values()
        client_id = _secret(self._auth.client_id) or values.get("client_id")
        if not client_id:
            return None
        redirect = _redirect_uri(self._auth.redirect_port)
        self._client = OAuthClientInformationFull(
            redirect_uris=[redirect],
            token_endpoint_auth_method="none"
            if not (_secret(self._auth.client_secret) or values.get("client_secret"))
            else "client_secret_basic",
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            client_id=str(client_id),
            client_secret=values.get("client_secret")
            or _secret(self._auth.client_secret),
        )
        return self._client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        """Persist dynamic client registration data."""
        self._client = client_info
        values = self._values()
        values.update(
            {
                "client_id": client_info.client_id,
                "client_secret": client_info.client_secret,
            }
        )
        self._save(values)

    def secret_values(self) -> list[str | None]:
        """Values to scrub from error strings (never from span attributes)."""
        values = self._values()
        return [
            _secret(self._auth.client_secret),
            _secret(self._auth.access_token),
            _secret(self._auth.refresh_token),
            str(values.get("access_token")) if values.get("access_token") else None,
            str(values.get("refresh_token")) if values.get("refresh_token") else None,
        ]


def _redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}/callback"


class _LoopbackCallback:
    """Capture the authorization code on a one-shot loopback listener."""

    def __init__(self, port: int) -> None:
        self.port = port

    async def __call__(self) -> tuple[str, str | None]:
        return await asyncio.to_thread(self._serve_once)

    def _serve_once(self) -> tuple[str, str | None]:
        captured: dict[str, list[str]] = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler seam
                parsed = urlsplit(self.path)
                captured.update(parse_qs(parsed.query))
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"OryaAgent MCP OAuth callback complete.")

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = HTTPServer(("127.0.0.1", self.port), Handler)
        try:
            server.handle_request()
        finally:
            server.server_close()
        code = (captured.get("code") or [""])[0]
        state = (captured.get("state") or [None])[0]
        return code, state


def _redirect_logger(server: str) -> Any:
    async def handler(url: str) -> None:
        endpoint = urlunsplit(urlsplit(url)._replace(query="", fragment=""))
        logger.info("MCP OAuth authorization required for %s: %s", server, endpoint)
        try:
            await asyncio.to_thread(webbrowser.open, url)
        except Exception:  # noqa: BLE001 - headless hosts are normal
            logger.debug("browser open failed for MCP OAuth flow", exc_info=True)

    return handler


def build_oauth_auth(
    spec: MCPServerSpec,
    *,
    storage: TokenStorage | None = None,
    redirect_handler: Any = None,
    callback_handler: Any = None,
) -> httpx.Auth | None:
    """Build an SDK OAuth provider for an HTTP server, or ``None`` for stdio."""
    settings = get_settings()
    if not spec.url or spec.auth is None or spec.auth.mode != "oauth":
        return None
    if not settings.mcp_oauth_enabled:
        logger.warning("MCP OAuth is disabled for %s (degrade)", spec.name)
        return None
    auth = spec.auth
    port = (
        auth.redirect_port
        if auth.redirect_port > 0
        else settings.mcp_oauth_redirect_port
    )
    store_path = (
        Path(auth.token_store).expanduser()
        if auth.token_store
        else Path(settings.mcp_oauth_token_store).expanduser()
        if settings.mcp_oauth_token_store
        else None
    )
    store = storage or EnvFileTokenStorage(auth, store_path)
    metadata = OAuthClientMetadata(
        redirect_uris=[_redirect_uri(port)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none"
        if not _secret(auth.client_secret)
        else "client_secret_basic",
        scope=_secret(auth.scopes),
        client_name="OryaAgent",
    )
    return OAuthClientProvider(
        server_url=spec.url,
        client_metadata=metadata,
        storage=store,
        redirect_handler=redirect_handler or _redirect_logger(spec.name),
        callback_handler=callback_handler or _LoopbackCallback(port),
        timeout=settings.mcp_oauth_timeout_s,
        client_metadata_url=auth.client_metadata_url,
    )


def build_mcp_http_client_factory() -> Any:
    """Factory for the SDK's legacy HTTP transport with per-request trace headers."""

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        client = create_mcp_http_client(headers, timeout, auth)

        async def inject(request: httpx.Request) -> None:
            for key, value in inject_trace_headers().items():
                request.headers[key] = value

        client.event_hooks.setdefault("request", []).append(inject)
        return client

    return factory


def oauth_secret_values(spec: MCPServerSpec) -> list[str | None]:
    """Secrets to scrub from any outbound error string for this server."""
    if spec.auth is None:
        return []
    path = (
        Path(spec.auth.token_store).expanduser()
        if spec.auth.token_store
        else Path(get_settings().mcp_oauth_token_store).expanduser()
        if get_settings().mcp_oauth_token_store
        else None
    )
    return EnvFileTokenStorage(spec.auth, path).secret_values()
