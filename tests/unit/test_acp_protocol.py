"""Unit tests for the P-30 ACP Content-Length transport."""

from __future__ import annotations

import json

import pytest

from app.acp.protocol import (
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
