"""Tool: oriahs_delete - remove an indexed OriaHS document (P-04).

``DELETE /index/{doc_id}`` is the companion to ``oriahs_index``: a deleted
workspace file must not keep surfacing in semantic search. Callers may pass
the indexed ``path`` as well, which clears the ``path → doc_ids`` cache seam
(``app/core/oriahs_docids.py``) and invalidates cached results for that file.

A missing document is a normal outcome (plain text, no exception); transport
failures are actionable ToolExceptions. Deletions are never cached.
"""

from __future__ import annotations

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
from app.core.oriahs_docids import forget_doc_ids
from app.tools._validators import validate_path


@tool
async def oriahs_delete(
    doc_id: Annotated[str, "OriaHS document id returned by oriahs_index"],
    path: Annotated[
        str | None,
        "Optional indexed file path whose cached doc_id mapping should be cleared",
    ] = None,
    runtime: Annotated[ToolRuntime | None, InjectedToolArg] = None,
) -> str:
    """Delete one OriaHS document by id, optionally clearing its path mapping."""
    settings = get_settings()
    server_url = get_mcp_config().server_url
    clean_doc_id = doc_id.strip()
    started = time.monotonic()

    if not clean_doc_id:
        increment_mcp_call("delete", "error", server_url)
        emit_mcp_span(
            tool_name="delete",
            server_url=server_url,
            status="error",
            error="doc_id cannot be empty",
        )
        raise ToolException("doc_id cannot be empty")

    if not settings.oriahs_delete_enabled:
        increment_mcp_call("delete", "degraded", server_url)
        emit_mcp_span(
            tool_name="delete",
            server_url=server_url,
            status="degraded",
            source="kill_switch",
        )
        return ORIAHS_FALLBACK_MESSAGE

    resolved_path = None
    if path and path.strip():
        try:
            resolved_path = validate_path(path)
        except ToolException as exc:
            increment_mcp_call("delete", "error", server_url)
            emit_mcp_span(
                tool_name="delete",
                server_url=server_url,
                status="error",
                error=str(exc),
            )
            raise ToolException(f"Invalid path: {exc}") from exc

    try:
        deleted = await get_oriahs_client().delete(clean_doc_id)
    except Exception as exc:
        increment_mcp_call("delete", "error", server_url)
        increment_mcp_connection_error(server_url, "delete_failed")
        emit_mcp_span(
            tool_name="delete",
            server_url=server_url,
            status="error",
            error=str(exc),
            delete_doc_id=clean_doc_id,
        )
        raise ToolException(
            f"Deletion unavailable: {exc}. Please check OriaHS server availability."
        ) from exc

    status = "success" if deleted else "degraded"
    duration_ms = (time.monotonic() - started) * 1000
    increment_mcp_call("delete", status, server_url)
    observe_mcp_latency("delete", server_url, duration_ms)
    emit_mcp_span(
        tool_name="delete",
        server_url=server_url,
        status=status,
        latency_ms=duration_ms,
        delete_doc_id=clean_doc_id,
        delete_path=str(resolved_path) if resolved_path else None,
    )

    if resolved_path is not None:
        await forget_doc_ids(resolved_path)

    if deleted:
        return f"Deleted OriaHS document {clean_doc_id}"
    return (
        f"OriaHS document {clean_doc_id} was not found (already deleted?) "
        f"via {ORIAHS_FALLBACK_MESSAGE}"
    )
