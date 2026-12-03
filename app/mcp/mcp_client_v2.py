"""MCP client V2 on the official SDK (P-28).

One :class:`MCPClientV2` per configured server: full ``initialize`` →
capabilities → ``notifications/initialized`` handshake (the SDK's
``ClientSession.initialize`` sends the notification), JSON-RPC tool calls
over stdio or streamable-HTTP, per-server locking (never a global one),
explicit factory lifecycle with reset, degrade-on-failure and spans.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import CallToolResult, TextContent

from app.core.config import get_settings
from app.core.observability.spans import timed_span
from app.mcp.registry import MCPServerSpec, get_mcp_registry

logger = logging.getLogger(__name__)


class MCPConnectionError(RuntimeError):
    """Server could not be opened/handed over (degrade, never crash)."""


class MCPToolError(RuntimeError):
    """A tool call returned ``isError=true`` or failed."""


@dataclass
class MCPServerStats:
    """Per-server health/call counters (source of /metrics and /health)."""

    server: str
    up: bool = False
    degraded: bool = False
    tools: int = 0
    calls: dict[str, int] = field(default_factory=dict)
    last_error: str | None = None
    latency_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        """Snapshot for the health and metrics endpoints."""
        return {
            "server": self.server,
            "up": self.up,
            "degraded": self.degraded,
            "tools": self.tools,
            "calls": dict(self.calls),
            "last_error": self.last_error,
            "latency_ms": self.latency_ms,
        }


class MCPClientV2:
    """One officially-compliant MCP session for one external server."""

    def __init__(
        self,
        spec: MCPServerSpec,
        *,
        stats: MCPServerStats | None = None,
        timeout_s: float | None = None,
        max_retries: int | None = None,
    ) -> None:
        self.spec = spec
        settings = get_settings()
        self.timeout_s = (
            spec.timeout_s
            if spec.timeout_s is not None
            else timeout_s
            if timeout_s is not None
            else settings.mcp_timeout_s
        )
        self.max_retries = (
            spec.max_retries
            if spec.max_retries is not None
            else max_retries
            if max_retries is not None
            else settings.mcp_max_retries
        )
        self.stats = stats or MCPServerStats(spec.name)
        self._lock = asyncio.Lock()
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._capabilities: Any = None

    @property
    def connected(self) -> bool:
        """Whether the MCP session is open."""
        return self._session is not None

    def note_degraded(self, error: str) -> None:
        """Mark the server degraded (tools must be withheld, no exception)."""
        self.stats.up = False
        self.stats.degraded = True
        self.stats.last_error = error[:500]

    async def open(self) -> MCPClientV2:
        """Connect with exponential backoff (at most ``max_retries`` retries)."""
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                await self._connect_once()
                self.stats.up = True
                self.stats.degraded = False
                self.stats.last_error = None
                return self
            except Exception as exc:  # noqa: BLE001 - transport errors vary
                last_error = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
        message = f"MCP server {self.spec.name!r} unavailable: {last_error}"
        self.note_degraded(message)
        raise MCPConnectionError(message) from last_error

    async def _connect_once(self) -> None:
        stack = AsyncExitStack()
        started = time.monotonic()
        try:
            if self.spec.command:
                env = dict(os.environ)
                env.update(self.spec.env)
                params = StdioServerParameters(
                    command=self.spec.command,
                    args=list(self.spec.args),
                    env=env,
                    cwd=self.spec.cwd,
                )
                transport = stdio_client(params)
            else:
                transport = streamablehttp_client(
                    self.spec.url or "",
                    headers=self.spec.headers or None,
                    timeout=self.timeout_s,
                )
            read, write, *_ = await stack.enter_async_context(transport)
            session = await stack.enter_async_context(
                ClientSession(
                    read,
                    write,
                    read_timeout_seconds=timedelta(seconds=self.timeout_s),
                )
            )
            with timed_span(
                span_type="mcp.initialize",
                name=f"mcp.initialize:{self.spec.name}",
                attributes={
                    "mcp.server": self.spec.name,
                    "mcp.transport": "stdio" if self.spec.command else "http",
                    "mcp.duration_ms": 0,
                },
            ) as attrs:
                result = await asyncio.wait_for(
                    session.initialize(), timeout=self.timeout_s
                )
                attrs["mcp.protocol_version"] = result.protocolVersion
                attrs["mcp.duration_ms"] = round((time.monotonic() - started) * 1000, 2)
            if result.capabilities is None or result.capabilities.tools is None:
                raise MCPConnectionError(
                    f"MCP server {self.spec.name!r} has no tools capability"
                )
        except BaseException:
            await stack.aclose()
            raise
        self._stack = stack
        self._session = session
        self._capabilities = result.capabilities

    async def close(self) -> None:
        """Release the transport and session (never raises)."""
        stack, self._stack = self._stack, None
        self._session = None
        self.stats.up = False
        if stack is not None:
            try:
                await stack.aclose()
            except Exception as exc:  # noqa: BLE001 - shutdown best effort
                logger.warning("MCP close failed for %s: %s", self.spec.name, exc)

    async def health_check(self) -> bool:
        """Probe the live session with an MCP ``ping`` request."""
        if self._session is None:
            return False
        try:
            async with self._lock:
                await asyncio.wait_for(
                    self._session.send_ping(), timeout=self.timeout_s
                )
            self.stats.up = True
            self.stats.degraded = False
            self.stats.last_error = None
            return True
        except Exception as exc:  # noqa: BLE001 - degrade, never raise
            self.note_degraded(str(exc))
            return False

    async def list_tools(self) -> list[dict[str, Any]]:
        """List all remote tools (paginated) as dicts with ``inputSchema``."""
        if self._session is None:
            raise MCPConnectionError(f"MCP server {self.spec.name!r} is not connected")
        async with self._lock:
            tools: list[dict[str, Any]] = []
            cursor: str | None = None
            try:
                while True:
                    page = await asyncio.wait_for(
                        self._session.list_tools(cursor=cursor), timeout=self.timeout_s
                    )
                    tools.extend(
                        {
                            "name": tool.name,
                            "description": tool.description or "",
                            "inputSchema": tool.inputSchema,
                        }
                        for tool in page.tools
                    )
                    cursor = page.nextCursor
                    if not cursor:
                        break
            except Exception as exc:  # noqa: BLE001
                self.note_degraded(str(exc))
                raise MCPConnectionError(
                    f"Failed to list tools on {self.spec.name!r}: {exc}"
                ) from exc
        self.stats.tools = len(tools)
        return tools

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> str:
        """Call a remote tool and return its textual content."""
        if self._session is None:
            raise MCPConnectionError(f"MCP server {self.spec.name!r} is not connected")
        started = time.monotonic()
        status = "success"
        with timed_span(
            span_type="mcp.call",
            name=f"mcp.call:{self.spec.name}:{name}",
            attributes={
                "mcp.server": self.spec.name,
                "mcp.tool": name,
                "mcp.duration_ms": 0,
                "mcp.status": status,
            },
        ) as attrs:
            try:
                async with self._lock:
                    result: CallToolResult = await asyncio.wait_for(
                        self._session.call_tool(name, arguments or {}),
                        timeout=self.timeout_s,
                    )
                text = _result_text(result)
                if result.isError:
                    status = "error"
                    raise MCPToolError(f"MCP tool {name} failed: {text[:500]}")
                return text
            except MCPToolError:
                status = "error"
                raise
            except Exception as exc:  # noqa: BLE001 - transport errors vary
                status = "error"
                self.note_degraded(str(exc))
                raise MCPToolError(f"MCP tool {name} failed: {exc}") from exc
            finally:
                elapsed = round((time.monotonic() - started) * 1000, 2)
                attrs["mcp.duration_ms"] = elapsed
                attrs["mcp.status"] = status
                self.stats.latency_ms = elapsed
                self.stats.calls[status] = self.stats.calls.get(status, 0) + 1

    async def list_resources(self) -> list[dict[str, Any]]:
        """Read-only resource listing (capability-gated)."""
        if self._session is None or self._capabilities.resources is None:
            return []
        result = await asyncio.wait_for(
            self._session.list_resources(), timeout=self.timeout_s
        )
        return [item.model_dump(mode="json") for item in result.resources]

    async def read_resource(self, uri: str) -> str:
        """Read one resource by URI (capability-gated)."""
        if self._session is None or self._capabilities.resources is None:
            raise MCPConnectionError("resources capability is unavailable")
        result = await asyncio.wait_for(
            self._session.read_resource(uri), timeout=self.timeout_s
        )
        return "\n".join(getattr(item, "text", "") or "" for item in result.contents)

    async def list_prompts(self) -> list[dict[str, Any]]:
        """Read-only prompt listing (capability-gated)."""
        if self._session is None or self._capabilities.prompts is None:
            return []
        result = await asyncio.wait_for(
            self._session.list_prompts(), timeout=self.timeout_s
        )
        return [item.model_dump(mode="json") for item in result.prompts]


def _result_text(result: CallToolResult) -> str:
    """Flatten MCP content blocks into one textual payload."""
    parts: list[str] = []
    for item in result.content:
        if isinstance(item, TextContent):
            parts.append(item.text)
        elif hasattr(item, "text"):
            parts.append(str(item.text))
        else:
            parts.append(item.model_dump_json())
    if not parts and result.structuredContent is not None:
        parts.append(json.dumps(result.structuredContent, ensure_ascii=False))
    return "\n".join(parts)


class MCPClientFactory:
    """Explicit injection seam: create/open/close clients, expose stats."""

    def __init__(self, specs: list[MCPServerSpec] | None = None) -> None:
        self.specs = specs if specs is not None else get_mcp_registry()
        self._clients: dict[str, MCPClientV2] = {}
        self._stats: dict[str, MCPServerStats] = {
            spec.name: MCPServerStats(spec.name) for spec in self.specs
        }

    def create(self, spec: MCPServerSpec) -> MCPClientV2:
        """Create (or replace) one client for a server spec."""
        stats = self._stats.setdefault(spec.name, MCPServerStats(spec.name))
        client = MCPClientV2(spec, stats=stats)
        self._clients[spec.name] = client
        return client

    async def open_all(self) -> dict[str, MCPClientV2]:
        """Open every configured server; each failure degrades independently."""
        for spec in self.specs:
            client = self.create(spec)
            try:
                await client.open()
            except MCPConnectionError as exc:
                logger.warning("MCP server degraded: %s", exc)
        return self._clients

    async def close_all(self) -> None:
        """Close all sessions (best effort, order-independent)."""
        for client in list(self._clients.values()):
            await client.close()
        self._clients.clear()

    def clients(self) -> dict[str, MCPClientV2]:
        """Open client map (server name → client)."""
        return self._clients

    def stats_for(self, server: str) -> MCPServerStats:
        """Get or create the stats slot for a server name."""
        return self._stats.setdefault(server, MCPServerStats(server))

    def stats(self) -> dict[str, dict[str, Any]]:
        """Snapshot of every known server's stats."""
        return {name: stat.as_dict() for name, stat in self._stats.items()}


_factory: MCPClientFactory | None = None
_factory_lock = threading.RLock()


def get_mcp_client_factory() -> MCPClientFactory:
    """Cached factory; use :func:`reset_mcp_client_factory` to drop it."""
    global _factory
    with _factory_lock:
        if _factory is None:
            _factory = MCPClientFactory()
        return _factory


def reset_mcp_client_factory() -> None:
    """Drop the cached factory (call ``close_all`` first in a live app)."""
    global _factory
    with _factory_lock:
        _factory = None


def get_mcp_stats() -> dict[str, dict[str, Any]]:
    """Per-server health/call stats for /metrics and /health."""
    return get_mcp_client_factory().stats()


def note_mcp_degraded(server: str, error: str) -> None:
    """Record a degradation from outside a client (e.g. the tool bridge)."""
    get_mcp_client_factory().stats_for(server).degraded = True
    get_mcp_client_factory().stats_for(server).last_error = error[:500]
