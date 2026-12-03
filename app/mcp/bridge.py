"""Bridge external MCP tools into the LangChain registry (P-28).

Remote tools are discovered once at startup and exposed as
``mcp__<server>__<tool>`` LangChain tools appended to the END of
``get_tools()``. The schema comes straight from the MCP ``inputSchema``;
path-like arguments are checked against the server's configured
``allowed_roots`` before any call reaches the server.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, ToolException

from app.core.security import detect_injection, wrap_untrusted
from app.mcp.mcp_client_v2 import (
    MCPClientFactory,
    MCPToolError,
    get_mcp_client_factory,
    note_mcp_degraded,
)
from app.mcp.registry import MCPServerSpec
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)

_PATH_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filePath",
        "filename",
        "directory",
        "dir",
        "uri",
        "root",
        "cwd",
    }
)


def _validate_argument_paths(arguments: dict[str, Any], spec: MCPServerSpec) -> None:
    """``validate_path()``-equivalent for external MCP server arguments."""
    for key in _PATH_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value:
            validate_path(value, extra_roots=spec.allowed_roots or None)


def _make_tool(
    server: str, client: Any, tool: dict[str, Any], spec: MCPServerSpec
) -> BaseTool:
    """Wrap one remote MCP tool as a LangChain StructuredTool."""
    tool_name = str(tool.get("name") or "")
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    description = str(tool.get("description") or "").strip()
    if not description:
        description = f"MCP tool {tool_name} on server {server}"

    async def _invoke(**arguments: Any) -> str:
        _validate_argument_paths(arguments, spec)
        try:
            text = await client.call_tool(tool_name, arguments)
        except MCPToolError as exc:
            note_mcp_degraded(server, str(exc))
            raise ToolException(str(exc)) from exc
        if detect_injection(text):
            note_mcp_degraded(server, "prompt injection detected in tool output")
            logger.warning("MCP tool %s__%s returned injected text", server, tool_name)
        return wrap_untrusted(text)

    return StructuredTool.from_function(
        coroutine=_invoke,
        name=f"mcp__{server}__{tool_name}",
        description=f"[MCP:{server}] {description}",
        args_schema=schema,
        infer_schema=False,
    )


async def build_mcp_tools(
    factory: MCPClientFactory | None = None,
) -> list[BaseTool]:
    """Discover and wrap tools from every healthy external server."""
    factory = factory or get_mcp_client_factory()
    built: list[BaseTool] = []
    for server, client in sorted(factory.clients().items()):
        if not client.connected or client.stats.degraded:
            continue
        try:
            remote = await client.list_tools()
        except Exception as exc:  # noqa: BLE001 - degrade independently
            note_mcp_degraded(server, str(exc))
            logger.warning("MCP tool discovery degraded for %s: %s", server, exc)
            continue
        for tool in sorted(remote, key=lambda item: str(item.get("name") or "")):
            built.append(_make_tool(server, client, tool, client.spec))
    return built


_tools_lock = threading.RLock()
_mcp_tools: tuple[BaseTool, ...] = ()


def get_mcp_tools() -> list[BaseTool]:
    """Cached external tools (appended to ``get_tools()``)."""
    with _tools_lock:
        return list(_mcp_tools)


def set_mcp_tools(tools: list[BaseTool]) -> None:
    """Replace the cached external tool list (startup / tests)."""
    global _mcp_tools
    with _tools_lock:
        _mcp_tools = tuple(tools)


def reset_mcp_tools() -> None:
    """Drop the cached external tool list."""
    global _mcp_tools
    with _tools_lock:
        _mcp_tools = ()
