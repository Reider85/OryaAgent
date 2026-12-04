"""P-31 integration: real Content-Length framing against a mock LSP server.

The repo forces the Windows Selector event loop in tests (see
``app/core/agent.py``), which cannot spawn subprocesses. The mock server
therefore runs **in-process** over a real TCP socket pair, which exercises
the same byte-level framing and bidirectional requests as a spawned
language server without needing ``create_subprocess_exec``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.acp.protocol import FrameParser, encode_frame
from app.core.lsp.bus import LSPClient, LSPServerConfig
from app.core.lsp.protocol import path_to_uri

APPLY_EDIT_SERVER_ID = 9001


async def _send(writer: asyncio.StreamWriter, message: dict[str, Any]) -> None:
    writer.write(encode_frame(message))
    await writer.drain()


async def _mock_server(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Read Content-Length frames and emulate an LSP server."""
    parser = FrameParser()
    pending_apply_edit: Any = None
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                return
            for message in parser.feed(data):
                method = message.get("method")
                request_id = message.get("id")

                if (
                    pending_apply_edit is not None
                    and "method" not in message
                    and request_id == APPLY_EDIT_SERVER_ID
                ):
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": pending_apply_edit,
                            "result": message.get("result") or {},
                        },
                    )
                    pending_apply_edit = None
                    continue

                if method == "initialize":
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "capabilities": {
                                    "hoverProvider": True,
                                    "diagnosticProvider": {},
                                    "workspaceSymbolProvider": True,
                                }
                            },
                        },
                    )
                elif method == "textDocument/didOpen":
                    document = message.get("params", {}).get("textDocument") or {}
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "method": "textDocument/publishDiagnostics",
                            "params": {
                                "uri": document.get("uri"),
                                "diagnostics": [
                                    {
                                        "severity": 1,
                                        "message": "mock push error",
                                        "source": "mock-lsp",
                                        "range": {
                                            "start": {"line": 0, "character": 0},
                                            "end": {"line": 0, "character": 1},
                                        },
                                    }
                                ],
                            },
                        },
                    )
                elif method == "textDocument/hover":
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "contents": {
                                    "kind": "markdown",
                                    "value": "mock hover",
                                }
                            },
                        },
                    )
                elif method == "textDocument/diagnostic":
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "kind": "full",
                                "items": [
                                    {
                                        "severity": 1,
                                        "message": "mock pull error",
                                        "source": "mock-lsp",
                                        "range": {
                                            "start": {"line": 0, "character": 0},
                                            "end": {"line": 0, "character": 1},
                                        },
                                    }
                                ],
                            },
                        },
                    )
                elif method == "workspace/symbol":
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": [{"name": "MockSymbol", "kind": 12}],
                        },
                    )
                elif method == "mock/applyEdit":
                    pending_apply_edit = request_id
                    await _send(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": APPLY_EDIT_SERVER_ID,
                            "method": "workspace/applyEdit",
                            "params": {
                                "edit": message.get("params", {}).get("edit") or {}
                            },
                        },
                    )
                elif method == "shutdown":
                    await _send(
                        writer,
                        {"jsonrpc": "2.0", "id": request_id, "result": None},
                    )
                elif method == "exit":
                    return
    finally:
        writer.close()


def _client() -> LSPClient:
    return LSPClient(
        LSPServerConfig(
            language="mock",
            command=["unused"],
            file_extensions=[".py"],
            timeout=15,
        )
    )


async def _attach_client(client: LSPClient, workspace: Path) -> asyncio.StreamWriter:
    server = await asyncio.start_server(_mock_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    client._server = server  # type: ignore[attr-defined]
    await client.attach(reader, writer, workspace)
    return writer


async def test_mock_server_framing_hover_and_diagnostics(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")

    client = _client()
    writer = await _attach_client(client, tmp_path)
    try:
        hover = await client.hover(target, {"line": 0, "character": 0})
        assert hover["contents"]["value"] == "mock hover"

        diagnostics = await client.diagnostics(target)
        messages = {item["message"] for item in diagnostics}
        assert {"mock pull error", "mock push error"} <= messages

        pushed = await client.wait_for_diagnostics(target, timeout=5)
        assert any(item["message"] == "mock push error" for item in pushed)

        symbols = await client.symbol_search("Mock")
        assert symbols[0]["name"] == "MockSymbol"
    finally:
        await client.stop()
        writer.close()
        client._server.close()  # type: ignore[attr-defined]
        await client._server.wait_closed()  # type: ignore[attr-defined]


async def test_mock_server_initiates_apply_edit(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "editme.py"
    target.write_text("hello world", encoding="utf-8")

    client = _client()
    writer = await _attach_client(client, tmp_path)
    try:
        result = await client._send_request(
            "mock/applyEdit",
            {
                "edit": {
                    "changes": {
                        path_to_uri(target): [
                            {
                                "range": {
                                    "start": {"line": 0, "character": 0},
                                    "end": {"line": 0, "character": 5},
                                },
                                "newText": "goodbye",
                            }
                        ]
                    }
                }
            },
        )
        assert result == {"applied": True}
        assert target.read_text(encoding="utf-8") == "goodbye world"
    finally:
        await client.stop()
        writer.close()
        client._server.close()  # type: ignore[attr-defined]
        await client._server.wait_closed()  # type: ignore[attr-defined]
