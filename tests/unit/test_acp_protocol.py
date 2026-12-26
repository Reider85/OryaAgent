"""Unit tests for the P-30 ACP Content-Length transport and P-44 modes."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.acp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    FrameParser,
    ProtocolError,
    encode_frame,
    error_response,
    is_notification,
    is_request,
    is_response,
    success_response,
)
from app.acp.server import ACPServer, RpcError, available_modes, resolve_mode


def test_fragmentation_safe_parser_collects_three_chunks() -> None:
    """A frame split across arbitrary reads is decoded exactly once."""
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "session/prompt",
        "params": {"sessionId": "s", "prompt": [{"type": "text", "text": "hi"}]},
    }
    frame = encode_frame(message)
    parser = FrameParser()
    collected: list[dict] = []
    for chunk in (frame[:4], frame[4:17], frame[17:31], frame[31:]):
        collected.extend(parser.feed(chunk))
    assert collected == [message]


def test_multiple_frames_in_one_feed() -> None:
    first = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    second = {"jsonrpc": "2.0", "method": "session/cancel"}
    parser = FrameParser()
    assert parser.feed(encode_frame(first) + encode_frame(second)) == [first, second]


def test_content_length_counts_utf8_bytes() -> None:
    message = {"jsonrpc": "2.0", "id": 2, "result": {"text": "привет-мир"}}
    frame = encode_frame(message)
    header = frame.split(b"\r\n\r\n", 1)[0].decode("ascii")
    body = frame.split(b"\r\n\r\n", 1)[1]
    assert int(header.split(":", 1)[1]) == len(body)
    assert FrameParser().feed(frame) == [message]


def test_missing_content_length_is_protocol_error() -> None:
    with pytest.raises(ProtocolError):
        FrameParser().feed(b"X-Test: 1\r\n\r\n{}")


def test_invalid_json_is_protocol_error() -> None:
    frame = b"Content-Length: 3\r\n\r\n{nj"
    with pytest.raises(ProtocolError):
        FrameParser().feed(frame)


def test_oversized_body_is_rejected() -> None:
    message = {"jsonrpc": "2.0", "id": 1, "result": "x" * 100}
    with pytest.raises(ProtocolError):
        FrameParser(max_bytes=10).feed(encode_frame(message))


def test_non_object_body_is_rejected() -> None:
    frame = b"Content-Length: 2\r\n\r\n[]"
    with pytest.raises(ProtocolError):
        FrameParser().feed(frame)


def test_message_classification_helpers() -> None:
    request = {"jsonrpc": "2.0", "id": 1, "method": "x"}
    notification = {"jsonrpc": "2.0", "method": "x"}
    response = {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert is_request(request) and not is_notification(request)
    assert is_notification(notification) and not is_request(notification)
    assert is_response(response) and not is_request(response)


def test_response_builders() -> None:
    assert success_response(7, {"ok": True}) == {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {"ok": True},
    }
    error = error_response(None, INVALID_REQUEST, "bad", {"x": 1})
    assert error["error"] == {
        "code": INVALID_REQUEST,
        "message": "bad",
        "data": {"x": 1},
    }
    assert json.dumps(error)  # serializable


# --- P-44: availableModes and session/set_mode -------------------------------


def test_available_modes_uses_canonical_agent_modes() -> None:
    modes = available_modes()
    assert [mode["id"] for mode in modes] == ["build", "plan", "architect"]
    assert [mode["name"] for mode in modes] == ["Build", "Plan", "Architect"]
    assert all(mode["description"] for mode in modes)
    assert all(set(mode) == {"id", "name", "description"} for mode in modes)
    modes[0]["id"] = "mutated"
    assert available_modes()[0]["id"] == "build"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("build", "build"),
        ("PLAN", "plan"),
        (" architect ", "architect"),
        ("default", "build"),
        ("accept_edits", "build"),
        ("ACCEPT_EDITS", "build"),
        ("", "build"),
        (None, "build"),
    ],
)
def test_resolve_mode_accepts_agent_modes_and_legacy_aliases(
    raw: Any, expected: str
) -> None:
    assert resolve_mode(raw) == expected


@pytest.mark.parametrize("raw", ["yolo", "permissive", "small", "default-mode"])
def test_resolve_mode_rejects_unknown(raw: str) -> None:
    with pytest.raises(RpcError) as exc:
        resolve_mode(raw)
    assert exc.value.code == INVALID_PARAMS


class _RecordingWriter:
    """Collect decoded JSON-RPC frames written by the server."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self._parser = FrameParser()

    def write(self, data: bytes) -> None:
        self.messages.extend(self._parser.feed(data))

    async def drain(self) -> None:
        return None


class _StubAdapter:
    """Minimal adapter recording mode switches (no graph or settings)."""

    def __init__(self) -> None:
        self.modes: list[str] = []

    def set_agent_mode(self, mode: str) -> None:
        self.modes.append(mode)

    def set_client_capabilities(self, capabilities: Any) -> None:
        return None

    async def close(self) -> None:
        return None


async def test_set_mode_is_per_session_and_validated() -> None:
    adapters: dict[str, _StubAdapter] = {}
    writer = _RecordingWriter()

    async def _factory(*, session_id: str, **kwargs: Any) -> _StubAdapter:
        adapter = _StubAdapter()
        adapters[session_id] = adapter
        return adapter

    server = ACPServer(object(), writer, adapter_factory=_factory)
    first = await server._new_session({"sessionId": "s1"}, count=False)
    second = await server._new_session({"sessionId": "s2"}, count=False)

    assert first["modes"]["currentModeId"] == "build"
    assert [m["id"] for m in first["modes"]["availableModes"]] == [
        "build",
        "plan",
        "architect",
    ]
    assert second["modes"]["currentModeId"] == "build"

    writer.messages.clear()
    assert await server._set_mode({"sessionId": "s1", "modeId": "plan"}) == {}
    assert adapters["s1"].modes == ["plan"]
    assert adapters["s2"].modes == []
    assert server._session_modes == {"s1": "plan", "s2": "build"}
    assert writer.messages == [
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "s1",
                "update": {"sessionUpdate": "current_mode", "currentModeId": "plan"},
            },
        }
    ]

    with pytest.raises(RpcError) as exc:
        await server._set_mode({"sessionId": "s1", "modeId": "yolo"})
    assert exc.value.code == INVALID_PARAMS
    assert server._session_modes["s1"] == "plan"

    with pytest.raises(RpcError) as exc:
        await server._set_mode({"sessionId": "missing", "modeId": "plan"})
    assert exc.value.code == INVALID_PARAMS

    # Legacy aliases map to build and still emit a per-session notification.
    writer.messages.clear()
    await server._set_mode({"sessionId": "s1", "modeId": "accept_edits"})
    assert server._session_modes["s1"] == "build"
    assert adapters["s1"].modes == ["plan", "build"]
    assert writer.messages[0]["params"]["update"]["currentModeId"] == "build"
