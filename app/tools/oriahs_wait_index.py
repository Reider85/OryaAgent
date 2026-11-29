"""Tool: oriahs_wait_index - read-your-writes wait for OriaHS indexing (P-04).

Polls ``GET /index/status/{token}`` (the ``wait_for_index_token`` returned by
``oriahs_index``) until the backend reports ``done``/``dead`` or the configured
timeout elapses. A timeout or a dead job is a normal degradation: the tool
returns plain text and an ``mcp.call`` span, never an error banner in the UI
(PROD priority postulate). Transport failures are actionable ToolExceptions,
matching the sibling indexing tool.
"""

from __future__ import annotations

import asyncio
import time
from typing import Annotated

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.config import get_settings
from app.core.mcp_config import get_mcp_config
from app.core.observability.metrics import (
    increment_mcp_call,
    increment_mcp_connection_error,
    observe_mcp_latency,
)
from app.core.observability.spans import emit_mcp_span
from app.core.oriahs_client import ORIAHS_FALLBACK_MESSAGE, get_oriahs_client
from app.core.security import sanitize_untrusted, session_id_from_config

_SUCCESS_STATUSES = frozenset({"done", "completed", "success"})
_FAILURE_STATUSES = frozenset({"dead", "failed", "error"})


@tool
async def oriahs_wait_index(
    token: Annotated[
        str, "wait_for_index_token returned by oriahs_index (read-your-writes)"
    ],
    runtime: Annotated[ToolRuntime | None, InjectedToolArg] = None,
) -> str:
    """Wait for asynchronous OriaHS indexing to finish before searching."""
    settings = get_settings()
    server_url = get_mcp_config().server_url
    clean_token = token.strip()
    started = time.monotonic()

    if not clean_token:
        increment_mcp_call("wait_index", "error", server_url)
        emit_mcp_span(
            tool_name="wait_index",
            server_url=server_url,
            status="error",
            error="Token cannot be empty",
        )
        raise ToolException("Token cannot be empty")

    # P-04 kill-switch: degrade exactly like an absent backend.
    if not settings.oriahs_wait_index_enabled:
        increment_mcp_call("wait_index", "degraded", server_url)
        emit_mcp_span(
            tool_name="wait_index",
            server_url=server_url,
            status="degraded",
            source="kill_switch",
        )
        return ORIAHS_FALLBACK_MESSAGE

    deadline = started + settings.oriahs_wait_timeout_s
    polls = 0
    last_status = "pending"
    last_detail = ""
    try:
        client = get_oriahs_client()
        while True:
            body = await client.wait_index(clean_token)
            polls += 1
            if isinstance(body, dict):
                last_status = str(body.get("status", "pending")).lower()
                detail = body.get("message") or body.get("error") or ""
                last_detail = str(detail)
            else:
                last_status = "pending"
                last_detail = ""
            if last_status in _SUCCESS_STATUSES:
                status = "success"
                break
            if last_status in _FAILURE_STATUSES:
                status = "degraded"
                break
            if time.monotonic() >= deadline:
                status = "timeout"
                break
            await asyncio.sleep(settings.oriahs_wait_poll_interval_s)
    except Exception as exc:
        increment_mcp_call("wait_index", "error", server_url)
        increment_mcp_connection_error(server_url, "wait_index_failed")
        emit_mcp_span(
            tool_name="wait_index",
            server_url=server_url,
            status="error",
            error=str(exc),
        )
        raise ToolException(
            f"Wait-for-index unavailable: {exc}. "
            "Please check OriaHS server availability."
        ) from exc

    duration_ms = (time.monotonic() - started) * 1000
    increment_mcp_call("wait_index", status, server_url)
    observe_mcp_latency("wait_index", server_url, duration_ms)
    emit_mcp_span(
        tool_name="wait_index",
        server_url=server_url,
        status=status,
        latency_ms=duration_ms,
        wait_token=clean_token,
        wait_polls=polls,
        wait_status=last_status,
    )

    detail = ""
    if last_detail:
        detail = sanitize_untrusted(
            last_detail,
            source="oriahs_wait_index",
            session_id=session_id_from_config(getattr(runtime, "config", None)),
        )
    if status == "success":
        return f"Indexing done for token {clean_token}{f': {detail}' if detail else ''}"
    if status == "timeout":
        return (
            f"Indexing still in progress for token {clean_token} after "
            f"{settings.oriahs_wait_timeout_s:g}s (status={last_status}). "
            f"{ORIAHS_FALLBACK_MESSAGE}"
        )
    return (
        f"Indexing dead for token {clean_token} (status={last_status})"
        f"{f': {detail}' if detail else ''}. {ORIAHS_FALLBACK_MESSAGE}"
    )
