"""Manual acceptance for P-28 — real external MCP servers.

Skipped unless ``ORYA_MCP_REAL_TESTS=1``. Requires ``npx`` and network
access for the reference filesystem server.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from app.mcp.mcp_client_v2 import MCPClientV2
from app.mcp.registry import MCPServerSpec

pytestmark = pytest.mark.skipif(
    os.environ.get("ORYA_MCP_REAL_TESTS") != "1",
    reason="set ORYA_MCP_REAL_TESTS=1 for real external MCP servers",
)


async def test_npx_filesystem_server(tmp_path: Path):
    """Connect to @modelcontextprotocol/server-filesystem over stdio."""
    if shutil.which("npx") is None:
        pytest.skip("npx is not available")

    workdir = tmp_path or Path.cwd()
    client = MCPClientV2(
        MCPServerSpec(
            name="filesystem",
            command="npx",
            args=["-y", "@modelcontextprotocol/server-filesystem", str(workdir)],
            allowed_roots=[str(workdir)],
            timeout_s=30.0,
            max_retries=0,
        )
    )
    try:
        await client.open()
        tools = await client.list_tools()
        assert any(tool["name"] == "read_text_file" for tool in tools)
        (workdir / "p28.txt").write_text("p28", encoding="utf-8")
        text = await client.call_tool(
            "read_text_file", {"path": str(workdir / "p28.txt")}
        )
        assert "p28" in text
    finally:
        await client.close()
