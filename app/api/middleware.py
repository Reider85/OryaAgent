"""Middleware: request-id, tenant, auth, CORS, rate-limit (A-00/A-01/P-06).

Pure-ASGI wrappers (not ``BaseHTTPMiddleware``) so the SSE endpoints
(`/sessions/{id}/messages?stream=true`) stream through unbuffered.
Settings are read per request via ``get_settings()`` — tests sandbox the
env, call ``clear_settings_cache()`` and get enforcement on/off without
rebuilding the app.

Registration order in ``install_middleware`` matters: Starlette's
``add_middleware`` makes the *last* added the outermost layer, so the
execution order is request-id → tenant → CORS → auth → rate-limit →
routes: tenant binds the RLS context before auth/rate-limit, auth stamps
``user_id`` for rate-limit, and request-id/CORS wrap rejections so even
400/401/429 carry the trace headers.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import TYPE_CHECKING

from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.auth import AuthError, decode_token
from app.core.auth.rate_limit import RateDecision, get_rate_limiter
from app.core.config import get_settings
from app.core.tenants import DEFAULT_TENANT_ID, get_tenant_policy, with_current_tenant

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI

__all__ = [
    "AuthMiddleware",
    "RateLimitMiddleware",
    "RequestIdMiddleware",
    "SettingsCorsMiddleware",
    "TenantMiddleware",
    "install_middleware",
]

logger = logging.getLogger(__name__)

#: ``/learn`` + ``/sessions/{id}/learn`` — the anti-abuse 10 rpm endpoints.
_LEARN_PATH = re.compile(r"^/(learn|sessions/[^/]+/learn)$")


def _is_public(path: str, public_prefixes: list[str]) -> bool:
    """True for ``/health`` and children like ``/health/observability``."""
    for prefix in public_prefixes:
        if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
            return True
    return False


def _bearer_token(headers: Headers) -> str | None:
    value = headers.get("authorization")
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


async def _reject(send: Send, detail: str) -> None:
    """Send a minimal 401 JSON body with ``WWW-Authenticate: Bearer``."""
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
                (b"www-authenticate", b"Bearer"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _reject_too_many(send: Send, decision: RateDecision) -> None:
    """Send a 429 JSON body with ``Retry-After`` (A-01)."""
    body = json.dumps({"detail": "rate limit exceeded"}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 429,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
                (b"retry-after", str(decision.retry_after).encode("latin-1")),
                (b"x-ratelimit-limit", str(decision.limit).encode("latin-1")),
                (b"x-ratelimit-remaining", b"0"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestIdMiddleware:
    """Echo or mint ``X-Request-ID`` and expose it as ``request.state.request_id``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = Headers(scope=scope).get("x-request-id") or uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append(
                    (b"x-request-id", request_id.encode("latin-1"))
                )
            await send(message)

        await self.app(scope, receive, send_with_request_id)


async def _reject_bad_tenant(send: Send, detail: str) -> None:
    """Send a minimal 400 JSON body for an invalid ``X-Tenant-ID`` (P-06)."""
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 400,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class TenantMiddleware:
    """Resolve ``X-Tenant-ID`` and bind it for the request (P-06).

    With ``ORYA_RLS_ENABLED=false`` every request uses the default tenant —
    no header is read, so dev/existing clients are unaffected. When RLS is
    on, a header must be a valid UUID (400 otherwise); a missing header
    falls back to the default tenant. The binding lives in a ContextVar so
    the DB pool can apply it via ``SET LOCAL``; no SQL is issued here.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        tenant_id = DEFAULT_TENANT_ID
        if get_settings().rls_enabled:
            raw = Headers(scope=scope).get("x-tenant-id")
            if raw:
                try:
                    tenant_id = str(uuid.UUID(raw))
                except ValueError:
                    await _reject_bad_tenant(send, "invalid X-Tenant-ID")
                    return
        scope.setdefault("state", {})["tenant_id"] = tenant_id
        with with_current_tenant(tenant_id):
            await self.app(scope, receive, send)


class AuthMiddleware:
    """Enforce ``Authorization: Bearer <JWT>`` unless the path is public (A-00).

    ``ORYA_AUTH_ENABLED=false`` (default) passes everything through. On
    success the ``sub`` claim lands in ``request.state.user_id`` for A-01's
    per-user rate limiter. The Chainlit UI does not send a bearer yet —
    enabling auth gates it out until the UI login flow lands (separate
    ticket); that is why the kill-switch defaults to off for dev.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        if not settings.auth_enabled:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        # OPTIONS is CORS preflight — handled by the CORS layer above us.
        if scope.get("method") == "OPTIONS" or _is_public(
            path, settings.auth_public_path_list
        ):
            await self.app(scope, receive, send)
            return
        token = _bearer_token(Headers(scope=scope))
        if token is None:
            logger.debug("auth: no bearer token for %s", path)
            await _reject(send, "missing bearer token")
            return
        try:
            user_id = decode_token(token)
        except AuthError as exc:
            logger.debug("auth: rejected %s: %s", path, exc)
            await _reject(send, "invalid or expired token")
            return
        scope.setdefault("state", {})["user_id"] = user_id
        await self.app(scope, receive, send)


class RateLimitMiddleware:
    """Per-user (60 rpm) + per-endpoint (/learn 10 rpm) limits (A-01/P-06).

    ``ORYA_RATE_LIMIT_ENABLED=false`` (default) passes everything through —
    the same kill-switch stance as A-00 auth. Innermost layer: auth has
    already stamped ``scope["state"]["user_id"]`` by the time we run; when
    auth is off the bucket falls back to the client IP. ``ORYA_TRUSTED_CLIENTS``
    entries (user ids or IPs) skip limiting entirely, and the auth public
    prefixes (/health, /docs, ...) are exempt so probes never consume quota.

    Counters come from the ``get_rate_limiter()`` seam — Redis-backed in
    production, in-memory when Redis is unreachable (fail-open on Redis
    mid-flight errors, logged as warnings by the backend). With RLS enabled
    (P-06) the keys are tenant-scoped and per-tenant overrides from
    ``ORYA_TENANT_POLICIES`` replace the global rpm values.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        if not settings.rate_limit_enabled:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        # OPTIONS is CORS preflight — handled by the CORS layer above us.
        if scope.get("method") == "OPTIONS" or _is_public(
            path, settings.auth_public_path_list
        ):
            await self.app(scope, receive, send)
            return
        user_id = scope.get("state", {}).get("user_id")
        client_ip = (scope.get("client") or ("",))[0]
        identity = str(user_id) if user_id else (client_ip or "anonymous")
        trusted = settings.rate_limit_trusted_list
        if identity in trusted or (client_ip and client_ip in trusted):
            await self.app(scope, receive, send)
            return

        limiter = get_rate_limiter()
        tenant_id = scope.get("state", {}).get("tenant_id")
        if settings.rls_enabled and tenant_id:
            policy = get_tenant_policy(tenant_id)
            user_key = f"tenant:{tenant_id}:user:{identity}"
            learn_key = f"ep:tenant:{tenant_id}:{identity}:learn"
            rpm = policy.rate_limit_rpm or settings.rate_limit_rpm
            learn_rpm = policy.rate_limit_learn_rpm or settings.rate_limit_learn_rpm
        else:
            user_key = f"user:{identity}"
            learn_key = f"ep:{identity}:learn"
            rpm = settings.rate_limit_rpm
            learn_rpm = settings.rate_limit_learn_rpm
        decision = await limiter.hit(user_key, rpm)
        if decision.allowed and _LEARN_PATH.match(path):
            decision = await limiter.hit(learn_key, learn_rpm)
        if decision.allowed:
            await self.app(scope, receive, send)
            return
        logger.debug(
            "rate-limit: rejected %s %s (%s)", scope.get("method"), path, identity
        )
        await _reject_too_many(send, decision)


class SettingsCorsMiddleware:
    """CORSMiddleware with origins re-read whenever settings change.

    ``Starlette`` builds its middleware stack once per app; tests toggle
    ``ORYA_CORS_ORIGINS`` + ``clear_settings_cache()`` between cases, so the
    wrapper rebuilds the underlying CORSMiddleware only when the origin list
    actually differs.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._origins: tuple[str, ...] | None = None
        self._impl: CORSMiddleware | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        origins = tuple(get_settings().cors_origin_list)
        if self._impl is None or origins != self._origins:
            self._impl = CORSMiddleware(
                self.app,
                allow_origins=list(origins),
                allow_credentials=True,
                allow_methods=["*"],
                allow_headers=["*"],
            )
            self._origins = origins
        await self._impl(scope, receive, send)


def install_middleware(app: FastAPI) -> None:
    """Wire the A-00/A-01/P-06 stack: rate-limit, auth, CORS, tenant, request-id.

    Last added is outermost, so requests execute request-id → tenant → CORS →
    auth → rate-limit → routes: tenant binds the RLS context before everything
    else, rate-limit needs the ``user_id`` auth resolves, and rejections still
    pass back through CORS and get the trace header.
    """
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(AuthMiddleware)
    app.add_middleware(SettingsCorsMiddleware)
    app.add_middleware(TenantMiddleware)
    app.add_middleware(RequestIdMiddleware)
