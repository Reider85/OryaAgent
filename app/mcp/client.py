"""MCP client infrastructure for B-02 oriahs_search tool.

Provides the MCPClient class for communicating with oriahs-mcp server.
P-19: every ``call_tool`` injects W3C/MCP trace headers through the shared
``app.core.observability.propagation`` helper (fail-soft outside a turn).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from pydantic import BaseModel

from app.core.observability.propagation import inject_trace_headers

logger = logging.getLogger(__name__)


class MCPClientConfig(BaseModel):
    """Configuration for MCP client."""

    server_url: str = "http://localhost:8765"
    auth_token: str | None = None
    timeout: float = 10.0
    max_retries: int = 3


class MCPToolCall(BaseModel):
    """MCP tool call request."""

    name: str
    arguments: dict[str, Any]


class MCPToolResult(BaseModel):
    """MCP tool call result."""

    content: list[dict[str, Any]]
    is_error: bool = False
    error: str | None = None


class MCPClient:
    """MCP client for communicating with oriahs-mcp server."""

    def __init__(self, config: MCPClientConfig):
        self.config = config
        headers = {}
        if config.auth_token:
            headers["Authorization"] = f"Bearer {config.auth_token}"

        self._http_client = httpx.AsyncClient(
            base_url=config.server_url,
            headers=headers,
            timeout=config.timeout,
        )
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._http_client.aclose()

    async def health_check(self) -> bool:
        """Check if MCP server is healthy."""
        try:
            response = await self._http_client.get("/health")
            response.raise_for_status()
            return True
        except Exception as e:
            logger.warning(f"MCP health check failed: {e}")
            return False

    async def list_tools(self) -> list[dict[str, Any]]:
        """List available tools from MCP server."""
        try:
            response = await self._http_client.get("/tools")
            response.raise_for_status()
            data = response.json()
            return data.get("tools", [])
        except Exception as e:
            logger.error(f"Failed to list MCP tools: {e}")
            return []

    async def call_tool(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Call a tool on the MCP server (P-19: per-call trace headers)."""
        trace_headers = inject_trace_headers()
        async with self._lock:
            try:
                response = await self._http_client.post(
                    "/call",
                    json={"name": tool_name, "arguments": arguments},
                    headers=trace_headers,
                )
                response.raise_for_status()
                # httpx Response.json() is synchronous — awaiting it raises
                # "object dict can't be used in 'await' expression" against a
                # real server (and made every mock-based test fail).
                data = response.json()
                return data.get("content", [])
            except Exception as e:
                logger.error(f"Failed to call MCP tool {tool_name}: {e}")
                raise

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()


# Global MCP client instance
_mcp_client_instance: MCPClient | None = None
_mcp_config: MCPClientConfig | None = None


def get_mcp_client() -> MCPClient:
    """Get or create MCP client instance."""
    global _mcp_client_instance, _mcp_config

    if _mcp_client_instance is None:
        if _mcp_config is None:
            from app.core.mcp_config import get_mcp_config

            _mcp_config = get_mcp_config()

        _mcp_client_instance = MCPClient(_mcp_config)

    return _mcp_client_instance


def set_mcp_config(config: MCPClientConfig) -> None:
    """Set MCP client configuration (call ``await close_mcp_client()`` first)."""
    global _mcp_config

    _mcp_config = config


async def close_mcp_client() -> None:
    """Close the global MCP client."""
    global _mcp_client_instance

    if _mcp_client_instance is not None:
        await _mcp_client_instance.close()
        _mcp_client_instance = None
