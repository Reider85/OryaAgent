"""Unit tests for the P-31 LSP transport (Content-Length + bidirectional)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.acp.protocol import FrameParser, encode_frame
from app.core.lsp.bus import LSPClient, LSPServerConfig, apply_text_edits
from app.core.lsp.diagnostics import DiagnosticsStore
from app.core.lsp.protocol import (
    LSPBaseProtocol,
    path_to_uri,
    uri_to_path,
)


class FakeWriter:
    """In-memory writer that records framed JSON-RPC messages."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        return None

    def messages(self) -> list[dict]:
        return FrameParser().feed(bytes(self.buffer))


def _client() -> LSPClient:
    return LSPClient(
        LSPServerConfig(
            language="python",
            command=["pyright-langserver", "--stdio"],
            file_extensions=[".py"],
        )
    )


def test_fragmented_frame_is_reassembled():
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "textDocument/hover",
        "params": {"text": "привет", "line": 0},
    }
    frame = encode_frame(message)
    # Split in the header, in the middle of a multi-byte char and near the end.
    cuts = [3, 12, len(frame) - 2]
    parser = FrameParser()
    pieces: list[bytes] = []
    start = 0
    for cut in cuts:
        pieces.append(frame[start:cut])
        start = cut
    pieces.append(frame[start:])

    collected: list[dict] = []
    for piece in pieces:
        collected.extend(parser.feed(piece))

    assert collected == [message]


def test_multiple_frames_in_one_chunk():
    first = {"jsonrpc": "2.0", "id": 1, "result": {"a": 1}}
    second = {"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics"}
    parser = FrameParser()
    assert parser.feed(encode_frame(first) + encode_frame(second)) == [first, second]


def test_supports_gates_undeclared_methods():
    protocol = LSPBaseProtocol(None, FakeWriter())
    protocol.set_server_capabilities({"hoverProvider": True})
    assert protocol.supports("textDocument/hover") is True
    assert protocol.supports("textDocument/definition") is False
    assert protocol.supports("workspace/symbol") is False


async def test_future_registered_before_write_and_response_resolves():
    writer = FakeWriter()
    protocol = LSPBaseProtocol(None, writer)
    observed: list[bool] = []

    class RaceWriter(FakeWriter):
        def write(self, data: bytes) -> None:
            super().write(data)
            message = FrameParser().feed(data)[0]
            observed.append(message["id"] in protocol._pending)
            asyncio.get_running_loop().call_soon(
                lambda m=message: asyncio.ensure_future(
                    protocol.dispatch(
                        {"jsonrpc": "2.0", "id": m["id"], "result": {"ok": True}}
                    )
                )
            )

    protocol.writer = RaceWriter()

    result = await protocol.send_request("textDocument/hover", {})

    assert result == {"ok": True}
    assert observed == [True]
    assert protocol.pending_requests == {}


async def test_unknown_response_is_ignored():
    protocol = LSPBaseProtocol(None, FakeWriter())
    # Must not raise when the id has no pending future.
    await protocol.dispatch({"jsonrpc": "2.0", "id": 999, "result": {}})


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


async def test_apply_workspace_edit_changes(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "mod.py"
    _write(target, "hello world")

    client = _client()
    result = await client.apply_workspace_edit(
        {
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
    )

    assert result == {"applied": True}
    assert target.read_text(encoding="utf-8") == "goodbye world"


async def test_apply_workspace_edit_document_changes(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "doc.py"
    _write(target, "x = 1\ny = 2\n")

    client = _client()
    result = await client.apply_workspace_edit(
        {
            "documentChanges": [
                {
                    "textDocument": {"uri": path_to_uri(target), "version": 1},
                    "edits": [
                        {
                            "range": {
                                "start": {"line": 1, "character": 0},
                                "end": {"line": 1, "character": 1},
                            },
                            "newText": "z",
                        }
                    ],
                }
            ]
        }
    )

    assert result["applied"] is True
    assert target.read_text(encoding="utf-8") == "x = 1\nz = 2\n"


async def test_apply_workspace_edit_outside_roots_is_reported(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    # An absolute path outside cwd / ~/.orya must be refused, not crash.
    outside = tmp_path.parent / "escape_lsp_p31.py"
    outside.write_text("secret", encoding="utf-8")
    try:
        client = _client()
        result = await client.apply_workspace_edit(
            {
                "changes": {
                    path_to_uri(outside): [
                        {"range": {"start": {}, "end": {}}, "newText": "x"}
                    ]
                }
            }
        )
        assert result["applied"] is False
        assert "failureReason" in result
    finally:
        outside.unlink(missing_ok=True)


def test_apply_text_edits_reverse_order():
    text = "abcdef"
    edits = [
        {
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": 0, "character": 1},
            },
            "newText": "X",
        },
        {
            "range": {
                "start": {"line": 0, "character": 4},
                "end": {"line": 0, "character": 6},
            },
            "newText": "YZ",
        },
    ]
    assert apply_text_edits(text, edits) == "XbcdYZ"


async def test_diagnostics_publish_and_wait():
    store = DiagnosticsStore()
    uri = "file:///tmp/x.py"
    waiter = asyncio.create_task(store.wait(uri, timeout=2.0))
    await asyncio.sleep(0)
    store.publish({"uri": uri, "diagnostics": [{"severity": 1, "message": "boom"}]})
    diagnostics = await waiter
    assert diagnostics == [{"severity": 1, "message": "boom"}]
    assert store.get(uri) == diagnostics


def test_uri_roundtrip(tmp_path: Path):
    target = tmp_path / "a b.py"
    assert uri_to_path(path_to_uri(target)) == target
