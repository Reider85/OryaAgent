"""Unit tests for P-28 — MCP → LangChain tool bridge."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import ToolException
from langchain_core.utils.function_calling import convert_to_openai_function

from app.core.config import clear_settings_cache
from app.core.security import UNTRUSTED_CONTENT_END, UNTRUSTED_CONTENT_START
from app.core.tools import get_tools
from app.mcp.bridge import (
    build_mcp_tools,
    get_mcp_tools,
    reset_mcp_tools,
    set_mcp_tools,
)
from app.mcp.mcp_client_v2 import (
    MCPClientFactory,
    MCPToolError,
    get_mcp_client_factory,
    reset_mcp_client_factory,
)
from app.mcp.registry import MCPServerSpec, reset_mcp_registry


class FakeClient:
    """Minimal client seam for bridge tests (no transport involved)."""

    def __init__(
        self,
        name: str,
        tools: list[dict[str, Any]],
        *,
        result: str = "remote text",
        error: str | None = None,
        connected: bool = True,
        degraded: bool = False,
        allowed_roots: list[str] | None = None,
    ) -> None:
        from app.mcp.mcp_client_v2 import MCPServerStats

        self.spec = MCPServerSpec(
            name=name,
            command="python",
            args=[],
            allowed_roots=allowed_roots or [],
        )
        self.connected = connected
        self.stats = MCPServerStats(name)
        self.stats.degraded = degraded
        self.tools = tools
        self.result = result
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[dict[str, Any]]:
        return self.tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((name, arguments))
        if self.error:
            raise MCPToolError(self.error)
        return self.result


_READ = {
    "name": "read_file",
    "description": "Read a file",
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    },
}
_WRITE = {
    "name": "write_file",
    "description": "Write a file",
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
        "required": ["path", "text"],
    },
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/settings/caches and attach ``tmp_path`` as the workspace."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("MCP_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()
    yield
    reset_mcp_tools()
    reset_mcp_client_factory()
    reset_mcp_registry()
    clear_settings_cache()


def _factory_with(**clients: FakeClient) -> MCPClientFactory:
    factory = get_mcp_client_factory()
    for name, client in clients.items():
        factory.stats_for(name)
        factory.clients()[name] = client
    return factory


async def test_tools_are_namespaced_and_sorted(tmp_path: Path):
    fake = FakeClient("filesystem", [_WRITE, _READ])
    tools = await build_mcp_tools(_factory_with(filesystem=fake))

    assert [tool.name for tool in tools] == [
        "mcp__filesystem__read_file",
        "mcp__filesystem__write_file",
    ]
    assert all(tool.description.startswith("[MCP:filesystem]") for tool in tools)
    fn = convert_to_openai_function(tools[0])
    assert fn["parameters"]["required"] == ["path"]


async def test_tools_append_at_end_of_get_tools():
    set_mcp_tools(await build_mcp_tools(_factory_with(srv=FakeClient("srv", [_READ]))))
    names = [tool.name for tool in get_tools()]

    assert names[-1] == "mcp__srv__read_file"
    assert names[:23] == [
        "read",
        "write",
        "edit",
        "bash",
        "grep",
        "glob",
        "list",
        "find",
        "delete",
        "mkdir",
        "move",
        "copy",
        "chmod",
        "git",
        "pkg",
        "oriahs_health",
        "oriahs_search",
        "oriahs_index",
        "code_chunker",
        "oriahs_wait_index",
        "oriahs_delete",
        "reindex_codebase",
        "memory_search",
    ]


async def test_call_wraps_untrusted_result_and_validates_path(tmp_path: Path):
    allowed = tmp_path / "mcp-root"
    allowed.mkdir()
    fake = FakeClient("srv", [_READ], allowed_roots=[str(allowed)])
    tool = (await build_mcp_tools(_factory_with(srv=fake)))[0]

    result = await tool.ainvoke({"path": str(allowed / "a.txt")})
    assert result.startswith(UNTRUSTED_CONTENT_START)
    assert result.endswith(UNTRUSTED_CONTENT_END)
    assert "remote text" in result
    assert fake.calls == [("read_file", {"path": str(allowed / "a.txt")})]

    with pytest.raises(ToolException, match="outside allowed roots"):
        await tool.ainvoke({"path": str(tmp_path.parent / "escape.txt")})


async def test_tool_error_degrades_server():
    factory = _factory_with(srv=FakeClient("srv", [_READ], error="boom"))
    tool = (await build_mcp_tools(factory))[0]

    with pytest.raises(ToolException, match="boom"):
        await tool.ainvoke({"path": "a.txt"})
    assert factory.stats()["srv"]["degraded"] is True
    assert "boom" in factory.stats()["srv"]["last_error"]


async def test_disconnected_and_degraded_servers_are_skipped():
    factory = _factory_with(
        down=FakeClient("down", [_READ], connected=False),
        bad=FakeClient("bad", [_READ], degraded=True),
        good=FakeClient("good", [_READ]),
    )
    tools = await build_mcp_tools(factory)
    assert [tool.name for tool in tools] == ["mcp__good__read_file"]


async def test_discovery_failure_degrades_independently():
    class Broken:
        spec = MCPServerSpec(name="broken", command="python", args=[])

        connected = True
        from app.mcp.mcp_client_v2 import MCPServerStats

        stats = MCPServerStats("broken")

        async def list_tools(self):
            raise MCPToolError("discovery failed")

    factory = _factory_with(broken=Broken())  # type: ignore[arg-type]
    assert await build_mcp_tools(factory) == []
    assert factory.stats()["broken"]["degraded"] is True


def test_reset_tools_empties_cache():
    set_mcp_tools([FakeClient("x", [_READ])])  # type: ignore[list-item]
    assert len(get_mcp_tools()) == 1
    reset_mcp_tools()
    assert get_mcp_tools() == []
