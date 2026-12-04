"""Bridge external MCP tools into the LangChain registry (P-28, P-29).

P-29 caches tools per server so ``tools/list_changed`` can refresh one
server without restarting its session. Remote tools are exposed as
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
    server: str,
    client: Any,
    tool: dict[str, Any],
    spec: MCPServerSpec,
    namespace: str = "mcp",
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
        name=f"{namespace}__{server}__{tool_name}",
        description=f"[MCP:{server}] {description}",
        args_schema=schema,
        infer_schema=False,
    )


def _wrap_remote_tools(
    server: str,
    client: Any,
    remote: list[dict[str, Any]],
    namespace: str = "mcp",
) -> tuple[BaseTool, ...]:
    """Wrap one server's tool listing in its own cache bucket."""
    return tuple(
        _make_tool(server, client, tool, client.spec, namespace)
        for tool in sorted(remote, key=lambda item: str(item.get("name") or ""))
    )


async def build_mcp_tools(
    factory: MCPClientFactory | None = None,
    *,
    namespace: str = "mcp",
    install: bool = True,
) -> list[BaseTool]:
    """Discover and wrap tools from every healthy external server.

    ``namespace`` prefixes the tool names (``mcp__<server>__<tool>`` by
    default; P-30 ACP uses ``acp__<server>__<tool>``). ``install=False``
    returns the tools without touching the process-wide cache — the
    per-session ACP bridge must not mutate global tool state.
    """
    factory = factory or get_mcp_client_factory()
    buckets: dict[str, tuple[BaseTool, ...]] = {}
    for server, client in sorted(factory.clients().items()):
        if not client.connected or client.stats.degraded:
            continue
        try:
            remote = await client.list_tools()
        except Exception as exc:  # noqa: BLE001 - degrade independently
            note_mcp_degraded(server, str(exc))
            logger.warning("MCP tool discovery degraded for %s: %s", server, exc)
            continue
        buckets[server] = _wrap_remote_tools(server, client, remote, namespace)
    if install:
        _replace_buckets(buckets)
    return [tool for bucket in buckets.values() for tool in bucket]


async def refresh_mcp_server_tools(
    server: str, factory: MCPClientFactory | None = None
) -> None:
    """Rebuild one server's tools after ``tools/list_changed`` (P-29)."""
    factory = factory or get_mcp_client_factory()
    client = factory.clients().get(server)
    if client is None or not client.connected or client.stats.degraded:
        _replace_bucket(server, None)
        return
    try:
        remote = await client.list_tools()
    except Exception as exc:  # noqa: BLE001 - degrade independently
        note_mcp_degraded(server, str(exc))
        logger.warning("MCP tool refresh degraded for %s: %s", server, exc)
        _replace_bucket(server, None)
        return
    _replace_bucket(server, _wrap_remote_tools(server, client, remote))


_tools_lock = threading.RLock()
_mcp_tools: tuple[BaseTool, ...] = ()
_mcp_tools_by_server: dict[str, tuple[BaseTool, ...]] = {}


def _replace_bucket(server: str, tools: tuple[BaseTool, ...] | None) -> None:
    with _tools_lock:
        if tools is None:
            _mcp_tools_by_server.pop(server, None)
        else:
            _mcp_tools_by_server[server] = tools


def _replace_buckets(buckets: dict[str, tuple[BaseTool, ...]]) -> None:
    global _mcp_tools
    with _tools_lock:
        _mcp_tools = ()
        _mcp_tools_by_server.clear()
        _mcp_tools_by_server.update(buckets)


def get_mcp_tools() -> list[BaseTool]:
    """Cached external tools (appended to ``get_tools()``)."""
    with _tools_lock:
        if _mcp_tools:
            return list(_mcp_tools)
        return [
            tool
            for server in sorted(_mcp_tools_by_server)
            for tool in _mcp_tools_by_server[server]
        ]


def set_mcp_tools(tools: list[BaseTool]) -> None:
    """Replace the cached external tool list (startup / tests)."""
    global _mcp_tools
    with _tools_lock:
        _mcp_tools = tuple(tools)
        _mcp_tools_by_server.clear()


def reset_mcp_tools() -> None:
    """Drop the cached external tool list."""
    global _mcp_tools
    with _tools_lock:
        _mcp_tools = ()
        _mcp_tools_by_server.clear()
