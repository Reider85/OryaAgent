"""Unit/e2e-style tests for P-06 — tenant middleware and policy wiring."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.api.middleware import RateLimitMiddleware, TenantMiddleware, install_middleware
from app.api.sessions import _cost_identity
from app.core.auth.rate_limit import RateDecision, set_rate_limiter
from app.core.config import clear_settings_cache
from app.core.cost_tracker import MemoryCostStore, set_cost_store
from app.core.llm.cost_router import resolve_turn_model
from app.core.tenants import (
    DEFAULT_TENANT_ID,
    get_current_tenant,
    set_current_tenant,
    with_current_tenant,
)

_TENANT = "44444444-4444-4444-4444-444444444444"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {
            "RLS_ENABLED",
            "TENANT_POLICIES",
            "RATE_LIMIT_ENABLED",
            "RATE_LIMIT_RPM",
            "RATE_LIMIT_LEARN_RPM",
        }:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    set_current_tenant(None)
    set_rate_limiter(None)
    set_cost_store(None)
    yield
    set_rate_limiter(None)
    set_cost_store(None)
    set_current_tenant(None)
    clear_settings_cache()


def _scope(headers: dict[str, str]) -> dict:
    return {
        "type": "http",
        "method": "GET",
        "path": "/sessions",
        "client": ("127.0.0.1", 1234),
        "headers": [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in headers.items()
        ],
        "state": {},
    }


def _capturing_app(captured: dict):
    async def inner(scope, receive, send):
        captured["state"] = scope["state"].get("tenant_id")
        captured["context"] = get_current_tenant()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    return inner


async def _invoke(middleware, scope: dict, captured: dict) -> list[dict]:
    if not hasattr(middleware, "app"):
        middleware = middleware(_capturing_app(captured))
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    await middleware(scope, lambda: None, send)
    return sent


async def test_rls_off_ignores_header_and_uses_default():
    captured: dict = {}
    await _invoke(
        TenantMiddleware(_capturing_app(captured)),
        _scope({"X-Tenant-ID": _TENANT}),
        captured,
    )
    assert captured == {"state": DEFAULT_TENANT_ID, "context": DEFAULT_TENANT_ID}


async def test_rls_on_uses_valid_header(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    clear_settings_cache()
    captured: dict = {}
    await _invoke(
        TenantMiddleware(_capturing_app(captured)),
        _scope({"X-Tenant-ID": _TENANT}),
        captured,
    )
    assert captured == {"state": _TENANT, "context": _TENANT}


async def test_rls_on_missing_header_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    clear_settings_cache()
    captured: dict = {}
    await _invoke(TenantMiddleware(_capturing_app(captured)), _scope({}), captured)
    assert captured == {"state": DEFAULT_TENANT_ID, "context": DEFAULT_TENANT_ID}


async def test_rls_on_rejects_invalid_tenant(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    clear_settings_cache()
    captured: dict = {}
    sent = await _invoke(
        TenantMiddleware(_capturing_app(captured)),
        _scope({"X-Tenant-ID": "nope"}),
        captured,
    )
    assert sent[0]["status"] == 400
    assert captured == {}


def test_installed_stack_exposes_tenant_to_routes(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    clear_settings_cache()
    app = FastAPI()

    @app.get("/tenant")
    def tenant(request: Request):
        return {"state": request.state.tenant_id, "context": get_current_tenant()}

    install_middleware(app)
    response = TestClient(app).get("/tenant", headers={"X-Tenant-ID": _TENANT})
    assert response.status_code == 200
    assert response.json() == {"state": _TENANT, "context": _TENANT}


class _Limiter:
    def __init__(self) -> None:
        self.keys: list[tuple[str, int]] = []

    async def hit(self, key: str, limit: int) -> RateDecision:
        self.keys.append((key, limit))
        return RateDecision(
            allowed=True, limit=limit, remaining=limit - 1, retry_after=0
        )


async def test_rate_limit_keys_and_limits_are_tenant_scoped(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    monkeypatch.setenv("ORYA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv(
        "ORYA_TENANT_POLICIES",
        json.dumps({_TENANT: {"rate_limit_rpm": 3, "rate_limit_learn_rpm": 2}}),
    )
    clear_settings_cache()
    limiter = _Limiter()
    set_rate_limiter(limiter)
    scope = _scope({})
    scope["state"]["tenant_id"] = _TENANT
    scope["state"]["user_id"] = "alice"
    captured: dict = {}
    await _invoke(RateLimitMiddleware(_capturing_app(captured)), scope, captured)
    assert limiter.keys == [(f"tenant:{_TENANT}:user:alice", 3)]


def test_cost_identity_is_namespaced_only_when_rls_is_on(
    monkeypatch: pytest.MonkeyPatch,
):
    request = SimpleNamespace(state=SimpleNamespace(user_id="alice", tenant_id=_TENANT))
    assert _cost_identity(request, "s1") == "user:alice"
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    clear_settings_cache()
    assert _cost_identity(request, "s1") == f"tenant:{_TENANT}:user:alice"
    anonymous = SimpleNamespace(state=SimpleNamespace(tenant_id=_TENANT))
    assert _cost_identity(anonymous, "s1") == f"tenant:{_TENANT}:session:s1"


async def test_tenant_policy_restricts_model_and_budget(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    monkeypatch.setenv("ORYA_COST_ROUTER_ENABLED", "true")
    monkeypatch.setenv(
        "ORYA_TENANT_POLICIES",
        json.dumps(
            {
                _TENANT: {
                    "daily_budget_usd": 1,
                    "allowed_models": ["claude-haiku-3.5"],
                }
            }
        ),
    )
    clear_settings_cache()
    store = MemoryCostStore()
    set_cost_store(store)
    identity = f"tenant:{_TENANT}:user:alice"
    await store.add_spend(identity, 1.5)
    with with_current_tenant(_TENANT):
        selection = await resolve_turn_model(identity, "claude-sonnet-3.5")
    assert selection.model == "claude-haiku-3.5"
    assert selection.blocked is True
    assert selection.ratio == 1.5
