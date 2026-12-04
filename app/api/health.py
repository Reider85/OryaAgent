"""Health endpoints (A-04)."""

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from httpx import AsyncClient, ConnectError, HTTPStatusError, TimeoutException

from app.core.config import get_settings
from app.core.github_actions import get_github_actions_monitor
from app.core.local_runner_health import get_system_health_overview
from app.core.observability.langfuse import get_export_stats
from app.core.observability.sdk import get_observability
from app.core.observability.spans import get_span_buffer
from app.core.oriahs_client import ORIAHS_FALLBACK_MESSAGE, get_oriahs_client
from app.mcp.client import get_mcp_client
from app.mcp.mcp_client_v2 import get_mcp_stats

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint for M-00 bootstrap verification."""
    return {"status": "ok", "message": "OryaAgent API is running"}


@router.get("/health/ready")
async def health_ready() -> Any:
    """Readiness including the OriaHS backend and oriahs-mcp facade (P-00).

    A down backend is a structured ``degraded`` response with HTTP 503 —
    never an unhandled exception. Full DB/Redis readiness stays in A-04's
    other probes; here the OriaHS path is the P-00 contract.
    """
    settings = get_settings()
    checks: dict[str, Any] = {}
    ready = True

    if not settings.oriahs_enabled:
        checks["oriahs"] = {"ok": True, "status": "disabled"}
    else:
        backend = await get_oriahs_client().health()
        checks["oriahs"] = {
            "ok": backend.ok,
            "status": backend.status,
            "latency_ms": backend.latency_ms,
            "error": backend.error,
            "checks": backend.checks,
        }
        ready = ready and backend.ok

    facade_ok = await get_mcp_client().health_check()
    checks["oriahs_mcp"] = {"ok": facade_ok}
    ready = ready and facade_ok

    # P-28: external MCP servers degrade independently — never fail the
    # whole readiness probe (the UI must not surface a broken extension).
    for name, stat in sorted(get_mcp_stats().items()):
        checks[f"mcp.{name}"] = {
            "ok": bool(stat["up"]) and not stat["degraded"],
            "status": "degraded"
            if stat["degraded"]
            else "up"
            if stat["up"]
            else "down",
            "tools": stat["tools"],
            "latency_ms": stat["latency_ms"],
            "error": stat["last_error"],
            "circuit": stat["circuit_state"],
            "auth": stat["auth_mode"],
        }

    body = {
        "status": "ready" if ready else "degraded",
        "checks": checks,
        "fallback": None if ready else ORIAHS_FALLBACK_MESSAGE,
    }
    if not ready:
        return JSONResponse(status_code=503, content=body)
    return body


@router.get("/health/observability")
async def health_observability() -> dict[str, Any]:
    """Check observability subsystem health."""
    settings = get_settings()
    span_buffer = get_span_buffer()
    langfuse = get_export_stats()
    observability = get_observability()
    mcp = get_mcp_stats()

    return {
        "sdk_enabled": settings.llm_trace_enabled,
        "exporter_connected": settings.llm_trace_exporter != "off",
        "guardrail_ready": settings.permission_audit_enabled,
        "span_buffer_size": len(span_buffer),
        # A-15: Langfuse OTLP exporter state (auto-on when configured)
        "langfuse_export_enabled": langfuse["enabled"],
        "langfuse_export_queued": langfuse["queued"],
        "langfuse_export_exported_total": langfuse["exported_total"],
        "langfuse_export_failed_total": langfuse["failed_total"],
        # A-16: OryaObservability SDK integration state
        "agent_obs_enabled": observability.enabled,
        "agent_obs_sdk_available": observability.sdk_available,
        "agent_obs_guardrail_enabled": settings.agent_obs_guardrail_enabled,
        # P-28: external MCP server/tool health (degrade is not an error)
        "mcp_servers_total": len(mcp),
        "mcp_servers_up": sum(1 for s in mcp.values() if s["up"]),
        "mcp_servers_degraded": sum(1 for s in mcp.values() if s["degraded"]),
        "mcp_tools_total": sum(s["tools"] for s in mcp.values()),
        # P-29: hardening state (no credentials are ever exposed here)
        "mcp_circuit_breaker_enabled": settings.mcp_circuit_breaker_enabled,
        "mcp_circuits_open": sum(
            1 for s in mcp.values() if s["circuit_state"] != "closed"
        ),
        "mcp_oauth_enabled": settings.mcp_oauth_enabled,
        "mcp_trace_propagation_enabled": settings.mcp_trace_propagation_enabled,
    }


@router.get("/health/sampler-proxy")
async def health_sampler_proxy() -> dict[str, Any]:
    """Check sampler-proxy service health."""
    settings = get_settings()
    # Empty URL means not configured
    if not settings.sampler_proxy_url:
        raise HTTPException(
            status_code=503, detail="sampler_proxy_url is not configured"
        )

    status_url = f"{settings.sampler_proxy_url.rstrip('/')}/sampler/status"

    try:
        async with AsyncClient(timeout=2.0) as client:
            response = await client.get(status_url)

            # Check if the response is successful (200 OK)
            if response.status_code == 200:
                try:
                    # A-17: best-effort parse sampler status body
                    body = response.json()
                    return {
                        "status": "ok",
                        "url": settings.sampler_proxy_url,
                        "latency_ms": None,  # GET doesn't have timing info
                        "status_code": response.status_code,
                        "current_rate": body.get("current_rate"),
                        "policy_reason": body.get("policy_reason"),
                    }
                except Exception:  # pragma: no cover - body not JSON
                    # Fallback: no body content
                    return {
                        "status": "ok",
                        "url": settings.sampler_proxy_url,
                        "latency_ms": None,
                        "status_code": response.status_code,
                    }
            else:
                raise HTTPException(
                    status_code=503,
                    detail=f"Sampler-proxy returned {response.status_code}",
                )

    except (ConnectError, TimeoutException) as exc:
        raise HTTPException(
            status_code=503, detail=f"Sampler-proxy unreachable: {str(exc)}"
        )
    except HTTPStatusError as exc:
        raise HTTPException(
            status_code=503, detail=f"Sampler-proxy unreachable: {str(exc)}"
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail=f"Sampler-proxy unexpected error: {str(exc)}"
        )


@router.get("/health/local-runners")
async def health_local_runners() -> dict[str, Any]:
    """Check local GitHub Actions runners health."""
    try:
        # Get GitHub Actions status
        # Existence guard: raises when the monitor was not initialized (GH disabled).
        get_github_actions_monitor()
        github_status = {
            "enabled": get_settings().github_actions_enabled,
            "local_runners_enabled": get_settings().local_runners_enabled,
        }

        # Get local runners health
        local_health = await get_system_health_overview()

        return {
            "github_actions": github_status,
            "local_runners": local_health,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/health/hybrid-mode")
async def health_hybrid_mode() -> dict[str, Any]:
    """Check hybrid mode overall health."""
    try:
        from app.core.hybrid_runner_router import get_hybrid_runner_router

        # Get GitHub Actions status
        # Existence guard: raises when the monitor was not initialized (GH disabled).
        get_github_actions_monitor()

        # Get runner selections
        router = get_hybrid_runner_router()
        selections = await router.get_runner_selections()

        # Calculate overall health
        total_workflows = len(selections)
        local_runners_count = sum(
            1 for s in selections.values() if s.runner_type.value == "self-hosted"
        )

        return {
            "github_actions_enabled": get_settings().github_actions_enabled,
            "local_runners_enabled": get_settings().local_runners_enabled,
            "total_workflows": total_workflows,
            "using_local_runners": local_runners_count,
            "switch_threshold": get_settings().github_actions_switch_threshold,
            "runner_selections": {
                key: {
                    "workflow": sel.workflow_name,
                    "repository": sel.repository,
                    "runner_type": sel.runner_type.value,
                    "reason": sel.reason,
                }
                for key, sel in selections.items()
            },
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
