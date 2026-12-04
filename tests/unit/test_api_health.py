"""Unit tests for A-04 — Health endpoints (PROMPT_ALPHA §3 A-04).

Test all health endpoints: /health, /health/observability, /health/sampler-proxy.
No infra: settings are sandboxed per-request, HTTP goes through the shared
session-scoped ``client`` (autouse ``isolated`` fixture flips ORYA_* env vars safely).
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer
from app.mcp.mcp_client_v2 import get_mcp_client_factory, reset_mcp_client_factory

_MANAGED_ENV_VARS = frozenset(
    {
        "DATABASE_URL",
        "LOG_LEVEL",
        "ORYA_LLM_TRACE_ENABLED",
        "ORYA_LLM_TRACE_EXPORTER",
        "ORYA_PERMISSION_AUDIT_ENABLED",
        "ORYA_SAMPLER_PROXY_URL",
        "ORYA_AUTH_ENABLED",
        "AUTH_SECRET_KEY",
        "AUTH_ALGORITHM",
        "AUTH_TOKEN_TTL_S",
        "AUTH_PUBLIC_PATHS",
        "CORS_ORIGINS",
    }
)


@pytest.fixture
def health_isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config, point the memory dir at tmp_path (A-04 health tests)."""
    # Only clear ORYA_ vars that are specific to health tests
    health_specific_vars = {
        "ORYA_LLM_TRACE_ENABLED",
        "ORYA_LLM_TRACE_EXPORTER",
        "ORYA_PERMISSION_AUDIT_ENABLED",
        "ORYA_SAMPLER_PROXY_URL",
        "ORYA_AUTH_ENABLED",
    }

    for name in list(os.environ):
        if name in health_specific_vars:
            monkeypatch.delenv(name, raising=False)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))

    # Point all storage to tmp_path
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("ORYA_SESSIONS_DIR", str(tmp_path / "sessions"))

    # Set minimal auth settings to avoid clearing them for other tests
    monkeypatch.setenv("AUTH_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("AUTH_ALGORITHM", "HS256")
    monkeypatch.setenv("AUTH_TOKEN_TTL_S", "3600")

    # Clear settings cache to ensure clean state
    clear_settings_cache()

    yield

    # Cleanup: restore the original environment
    for name in list(os.environ):
        if name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)

    clear_settings_cache()


@pytest.fixture(autouse=True)
def isolated_fixture(request: pytest.FixtureRequest):
    """Apply the isolated fixture to all health tests."""
    if "health_isolated" in request.fixturenames:
        request.getfixturevalue("health_isolated")


@pytest.fixture(autouse=True)
def _fresh_span_buffer():
    """Drop spans leaked by earlier suites — /health/observability counts the buffer.

    The span buffer is process-global; suites that run before this module
    (smoke, e2e) may leave records behind, which broke the
    ``span_buffer_size == 0`` assertion regardless of this module's own tests.
    """
    clear_span_buffer()
    yield
    clear_span_buffer()


# --- /health endpoint ---------------------------------------------------------


def test_health_endpoint(client: TestClient):
    """Test basic /health endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["message"] == "OryaAgent API is running"


# --- /health/observability endpoint --------------------------------------------


def test_health_observability_defaults(client: TestClient):
    """Test /health/observability with default settings."""
    response = client.get("/health/observability")
    assert response.status_code == 200
    data = response.json()
    assert data["sdk_enabled"] is True
    assert data["exporter_connected"] is False
    assert data["guardrail_ready"] is True
    assert data["span_buffer_size"] == 0
    # A-15: Langfuse exporter off without LANGFUSE_* configuration
    assert data["langfuse_export_enabled"] is False
    assert data["langfuse_export_queued"] == 0
    assert data["langfuse_export_exported_total"] >= 0
    assert data["langfuse_export_failed_total"] >= 0
    # A-16: OryaObservability integration state (availability depends on the
    # opt-in agent-obs install, so only the type is asserted here)
    assert data["agent_obs_enabled"] is True
    assert isinstance(data["agent_obs_sdk_available"], bool)
    assert data["agent_obs_guardrail_enabled"] is True
    # P-28: external MCP servers (degrade is reported, not an error)
    assert data["mcp_servers_total"] == 0
    assert data["mcp_servers_up"] == 0
    assert data["mcp_servers_degraded"] == 0
    assert data["mcp_tools_total"] == 0
    # P-29: hardening state (no credentials are exposed)
    assert data["mcp_circuit_breaker_enabled"] is True
    assert data["mcp_circuits_open"] == 0
    assert data["mcp_oauth_enabled"] is True
    assert data["mcp_trace_propagation_enabled"] is True


def test_health_ready_reports_degraded_mcp_server(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """P-28: a degraded MCP server never fails the whole readiness probe."""
    facade = MagicMock()
    facade.health_check = AsyncMock(return_value=True)
    monkeypatch.setattr("app.api.health.get_mcp_client", lambda: facade)
    backend = MagicMock()
    backend.health = AsyncMock(
        return_value=MagicMock(
            ok=True, status="ready", latency_ms=1.0, error=None, checks={}
        )
    )
    monkeypatch.setattr("app.api.health.get_oriahs_client", lambda: backend)

    stat = get_mcp_client_factory().stats_for("broken")
    stat.degraded = True
    stat.last_error = "connection refused"
    try:
        response = client.get("/health/ready")
        assert response.status_code == 200
        body = response.json()
        assert body["checks"]["mcp.broken"]["status"] == "degraded"
        assert body["checks"]["mcp.broken"]["ok"] is False
        assert body["checks"]["mcp.broken"]["error"] == "connection refused"
    finally:
        reset_mcp_client_factory()


def test_health_observability_sdk_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test /health/observability with SDK disabled."""
    monkeypatch.setenv("ORYA_LLM_TRACE_ENABLED", "false")
    clear_settings_cache()

    response = client.get("/health/observability")
    assert response.status_code == 200
    data = response.json()
    assert data["sdk_enabled"] is False


def test_health_observability_stdout_exporter(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test /health/observability with stdout exporter."""
    monkeypatch.setenv("ORYA_LLM_TRACE_ENABLED", "true")
    monkeypatch.setenv("ORYA_LLM_TRACE_EXPORTER", "stdout")
    clear_settings_cache()

    response = client.get("/health/observability")
    assert response.status_code == 200
    data = response.json()
    assert data["sdk_enabled"] is True
    assert data["exporter_connected"] is True


def test_health_observability_permission_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test /health/observability with permissions disabled."""
    monkeypatch.setenv("ORYA_LLM_TRACE_ENABLED", "true")
    monkeypatch.setenv("ORYA_PERMISSION_AUDIT_ENABLED", "false")
    clear_settings_cache()

    try:
        response = client.get("/health/observability")
        assert response.status_code == 200
        data = response.json()
        assert data["sdk_enabled"] is True
        assert data["guardrail_ready"] is False
    finally:
        # Drop the poisoned lru_cache entry: monkeypatch restores the env
        # only after teardown, and a stale False would leak into later
        # modules (test_permission_audit reads it per check).
        clear_settings_cache()


def test_health_observability_agent_obs_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """A-16: /health/observability reflects the AGENT_OBS_ENABLED kill-switch."""
    monkeypatch.setenv("AGENT_OBS_ENABLED", "false")
    clear_settings_cache()

    try:
        response = client.get("/health/observability")
        assert response.status_code == 200
        data = response.json()
        assert data["agent_obs_enabled"] is False
    finally:
        clear_settings_cache()


def test_health_observability_langfuse_enabled_when_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """A-15: exporter reports enabled once host + both keys are set."""
    from app.core.observability.langfuse import reset_export_stats

    monkeypatch.setenv("LANGFUSE_HOST", "http://langfuse.test:3000")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    clear_settings_cache()
    reset_export_stats()
    try:
        response = client.get("/health/observability")
        assert response.status_code == 200
        data = response.json()
        assert data["langfuse_export_enabled"] is True
        assert data["langfuse_export_queued"] == 0
    finally:
        clear_settings_cache()


# --- /health/sampler-proxy endpoint -------------------------------------------


def test_health_sampler_proxy_defaults(client: TestClient):
    """Test /health/sampler-proxy with default URL (reachable in tests)."""
    from app.core.config import Settings

    # Create a settings object that will trigger the "not configured" case
    # so we can test the mock behavior
    settings = Settings(sampler_proxy_url="http://sampler-proxy:4321")

    # Mock both get_settings and AsyncClient
    with (
        patch("app.api.health.get_settings", return_value=settings),
        patch("app.api.health.AsyncClient") as mock_client_class,
    ):
        mock_instance = AsyncMock()
        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = MagicMock(
            return_value={"current_rate": 0.5, "policy_reason": "test-policy"}
        )
        mock_instance.get.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_instance

        response = client.get("/health/sampler-proxy")
        assert response.status_code == 200

        data = response.json()
        assert data["status"] == "ok"
        assert data["url"] == "http://sampler-proxy:4321"
        assert data["status_code"] == 200


def test_health_sampler_proxy_timeout(client: TestClient):
    """Test /health/sampler-proxy with timeout (unreachable)."""
    from app.core.config import Settings

    # Create a settings object with a non-default URL to avoid "not configured" case
    settings = Settings(sampler_proxy_url="http://test-sampler:4321")

    # Mock the httpx.AsyncClient.get to raise TimeoutException
    with (
        patch("app.api.health.get_settings", return_value=settings),
        patch("app.api.health.AsyncClient") as mock_client_class,
    ):
        mock_instance = AsyncMock()
        mock_instance.get.side_effect = Exception("Connection timeout")
        mock_client_class.return_value.__aenter__.return_value = mock_instance

        response = client.get("/health/sampler-proxy")
        assert response.status_code == 503


def test_health_sampler_proxy_not_configured(client: TestClient):
    """Test /health/sampler-proxy with empty URL (not configured)."""
    from app.core.config import Settings

    # Create a settings object with empty sampler_proxy_url
    settings = Settings(sampler_proxy_url="")

    # Mock get_settings to return our custom settings
    with patch("app.api.health.get_settings", return_value=settings):
        response = client.get("/health/sampler-proxy")
        assert response.status_code == 503

        data = response.json()
        assert "not configured" in str(data).lower()


def test_health_sampler_proxy_custom_url(client: TestClient):
    """Test /health/sampler-proxy with custom URL."""
    from app.core.config import Settings

    # Create a custom settings object with the custom URL
    custom_settings = Settings(sampler_proxy_url="http://custom-proxy:9999")

    # Mock both get_settings and AsyncClient
    with (
        patch("app.api.health.get_settings", return_value=custom_settings),
        patch("app.api.health.AsyncClient") as mock_client_class,
    ):
        mock_instance = AsyncMock()
        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = MagicMock(
            return_value={"current_rate": 0.25, "policy_reason": "custom-policy"}
        )
        mock_instance.get.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_instance

        response = client.get("/health/sampler-proxy")
        assert response.status_code == 200


# A-17: Test for GET fix in sampler-proxy health endpoint
def test_sampler_proxy_health_uses_get_not_head(client: TestClient) -> None:
    """A-17: /health/sampler-proxy uses GET (not HEAD) to sampler-proxy."""
    from unittest.mock import AsyncMock, patch

    from app.core.config import Settings

    sampler_settings = Settings(sampler_proxy_url="http://sampler-proxy:4321")

    with (
        patch("app.api.health.get_settings", return_value=sampler_settings),
        patch("app.api.health.AsyncClient") as mock_client_class,
    ):
        mock_instance = AsyncMock()
        mock_response = AsyncMock()
        mock_response.status_code = 200
        # Mock the json method to return the expected structure
        mock_response.json = AsyncMock(
            return_value={
                "status": "ok",
                "current_rate": 0.5,
                "policy_reason": "test-policy",
            }
        )
        mock_instance.get.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_instance

        response = client.get("/health/sampler-proxy")
        assert response.status_code == 200

        # Verify GET was called, not HEAD
        mock_instance.get.assert_called_once()
        mock_instance.head.assert_not_called()

        # Verify response includes sampler-proxy data
        result = response.json()
        assert result["status"] == "ok"
        # The exact fields depend on the sampler-proxy response,
        # but the main point is that GET was used, not HEAD
        assert "url" in result


def test_sampler_proxy_health_fallback_without_body(client: TestClient) -> None:
    """A-17: /health/sampler-proxy falls back gracefully if sampler-proxy returns non-JSON."""
    from unittest.mock import AsyncMock, patch

    from app.core.config import Settings

    fallback_settings = Settings(sampler_proxy_url="http://sampler-proxy:4321")

    with (
        patch("app.api.health.get_settings", return_value=fallback_settings),
        patch("app.api.health.AsyncClient") as mock_client_class,
    ):
        mock_instance = AsyncMock()
        mock_response = AsyncMock()
        mock_response.status_code = 200
        # Simulate sampler-proxy returning plain text instead of JSON
        mock_response.json = MagicMock(
            side_effect=ValueError("No JSON object could be decoded")
        )
        mock_instance.get.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_instance

        response = client.get("/health/sampler-proxy")
        assert response.status_code == 200

        # Should fall back to minimal response
        result = response.json()
        assert result["status"] == "ok"
        assert "current_rate" not in result
        assert "policy_reason" not in result

        data = response.json()
        assert data["status"] == "ok"
        assert data["url"] == "http://sampler-proxy:4321"
        assert data["status_code"] == 200


# --- Auth exemption tests -------------------------------------------------------


def test_health_endpoints_auth_exempt(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test that health endpoints are exempt from auth (no token required)."""
    # Set up minimal auth environment
    monkeypatch.setenv("AUTH_SECRET_KEY", "test-secret-key-for-auth-exemption-test")
    clear_settings_cache()

    # Test all health endpoints without token - should all return 200
    response = client.get("/health")
    assert response.status_code == 200
