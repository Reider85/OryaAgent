"""ACP wire protocol: Content-Length framing over JSON-RPC 2.0 (P-30).

The Agent Client Protocol uses the same base transport as LSP: every
message is a UTF-8 JSON-RPC 2.0 object prefixed by a ``Content-Length``
header and a blank line. This module is deliberately dependency-free and
reusable by the P-31 LSP transport fix (``app/core/lsp/protocol.py``).

The parser is **fragmentation safe**: bytes may arrive split across any
number of reads (including in the middle of a header or a multi-byte
character) and complete frames are only decoded once the full body is
buffered. Both the reader and the encoder calculate the length in bytes,
not characters, which is the classic Unicode framing bug.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

#: Hard cap on a single frame body (P-29 style size limit for connectors).
MAX_FRAME_BYTES = 5 * 1024 * 1024

#: Cap on the header block before the body starts (defensive parsing).
MAX_HEADER_BYTES = 16 * 1024

#: JSON-RPC 2.0 error codes used by the server.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_HEADER_END = b"\r\n\r\n"


class ProtocolError(ValueError):
    """Malformed frame header or JSON body (recoverable at the transport)."""


class FrameParser:
    """Incremental ``Content-Length`` frame parser.

    Feed arbitrary byte chunks with :meth:`feed`; every complete message
    is returned as a decoded ``dict``. Incomplete trailing data stays in
    the internal buffer until the next :meth:`feed`.
    """

    def __init__(self, max_bytes: int = MAX_FRAME_BYTES) -> None:
        self.max_bytes = max_bytes
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[dict[str, Any]]:
        """Append bytes and return every message completed by this chunk."""
        if data:
            self._buffer.extend(data)
        messages: list[dict[str, Any]] = []
        while True:
            message = self._next_frame()
            if message is None:
                return messages
            messages.append(message)

    def _next_frame(self) -> dict[str, Any] | None:
        header_end = self._buffer.find(_HEADER_END)
        if header_end < 0:
            if len(self._buffer) > MAX_HEADER_BYTES:
                raise ProtocolError("frame header exceeds maximum size")
            return None
        if header_end > MAX_HEADER_BYTES:
            raise ProtocolError("frame header exceeds maximum size")
        header = bytes(self._buffer[:header_end])
        length = _content_length(header)
        if length < 0 or length > self.max_bytes:
            raise ProtocolError(f"invalid Content-Length: {length}")
        body_start = header_end + len(_HEADER_END)
        body_end = body_start + length
        if len(self._buffer) < body_end:
            return None
        body = bytes(self._buffer[body_start:body_end])
        del self._buffer[:body_end]
        try:
            message = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProtocolError(f"invalid JSON body: {exc}") from exc
        if not isinstance(message, dict):
            raise ProtocolError("JSON-RPC frame must be an object")
        return message


def _content_length(header: bytes) -> int:
    """Extract ``Content-Length`` from an ASCII header block."""
    try:
        text = header.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ProtocolError("frame header is not ASCII") from exc
    length: int | None = None
    for line in text.split("\r\n"):
        name, _, value = line.partition(":")
        if name.strip().lower() == "content-length":
            try:
                length = int(value.strip())
            except ValueError as exc:
                raise ProtocolError(f"invalid Content-Length: {value.strip()}") from exc
    if length is None:
        raise ProtocolError("missing Content-Length header")
    return length


def encode_frame(message: Mapping[str, Any]) -> bytes:
    """Serialize one JSON-RPC message with a byte-accurate header."""
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def is_request(message: Mapping[str, Any]) -> bool:
    """True for a JSON-RPC request (``method`` + ``id``)."""
    return "method" in message and "id" in message


def is_notification(message: Mapping[str, Any]) -> bool:
    """True for a JSON-RPC notification (``method`` without ``id``)."""
    return "method" in message and "id" not in message


def is_response(message: Mapping[str, Any]) -> bool:
    """True for a JSON-RPC response (``id`` without ``method``)."""
    return "id" in message and "method" not in message


def success_response(request_id: Any, result: Any) -> dict[str, Any]:
    """Build a JSON-RPC success response."""
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def error_response(
    request_id: Any,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    """Build a JSON-RPC error response."""
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}
