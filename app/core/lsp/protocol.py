"""LSP JSON-RPC 2.0 transport: Content-Length framing + bidirectional (P-31).

The Language Server Protocol uses the same ``Content-Length`` frame format
as the Agent Client Protocol, so the byte-accurate parser/encoder live in
:mod:`app.acp.protocol` (P-30) and are reused here. This module adds the
connection layer that the previous newline-delimited client lacked:

* requests are framed with ``Content-Length: N\\r\\n\\r\\n<body>``;
* the reader is fragmentation safe (split headers/bodies, multi-byte
  characters) because :class:`~app.acp.protocol.FrameParser` buffers bytes;
* responses are matched by id and the pending future is registered
  **before** the request is written (fixes the §23.3 race);
* server -> client requests (``workspace/applyEdit`` etc.) carry both
  ``id`` and ``method`` and are routed to handlers instead of being
  mistaken for responses;
* notifications (``textDocument/publishDiagnostics``) are dispatched
  without a reply.

The class is transport-agnostic: it accepts any duck-typed
``reader``/``writer`` pair, which keeps it unit-testable without spawning
a real language server.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import unquote, urlparse

from app.acp.protocol import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    MAX_FRAME_BYTES,
    FrameParser,
    ProtocolError,
    encode_frame,
    error_response,
    is_notification,
    is_request,
    is_response,
    success_response,
)

logger = logging.getLogger(__name__)

#: Outbound JSON-RPC id space (kept away from server-initiated ids).
_OUTBOUND_ID_BASE = 1_000_000

#: LSP method -> server capability key that authorises it.
_METHOD_CAPABILITIES: dict[str, str] = {
    "textDocument/hover": "hoverProvider",
    "textDocument/definition": "definitionProvider",
    "textDocument/references": "referencesProvider",
    "textDocument/rename": "renameProvider",
    "textDocument/codeAction": "codeActionProvider",
    "textDocument/diagnostic": "diagnosticProvider",
    "textDocument/formatting": "documentFormattingProvider",
    "textDocument/rangeFormatting": "documentRangeFormattingProvider",
    "workspace/symbol": "workspaceSymbolProvider",
    "textDocument/prepareCallHierarchy": "callHierarchyProvider",
    "callHierarchy/incomingCalls": "callHierarchyProvider",
    "callHierarchy/outgoingCalls": "callHierarchyProvider",
}


class JSONRPCError(Exception):
    """A JSON-RPC error response raised to the caller of ``send_request``."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class UnsupportedMethodError(JSONRPCError):
    """Raised when the server did not advertise the requested capability."""

    def __init__(self, method: str) -> None:
        super().__init__(
            -32601,
            f"server does not support {method}",
        )
        self.method = method


def path_to_uri(path: Any) -> str:
    """Return a ``file://`` URI for a filesystem path."""
    return path.as_uri() if hasattr(path, "as_uri") else f"file://{path}"


def uri_to_path(uri: str) -> Any:
    """Convert a ``file://`` URI to a :class:`pathlib.Path` (Windows-safe)."""
    from pathlib import Path

    parsed = urlparse(uri)
    path = unquote(parsed.path)
    # Windows URIs look like file:///C:/dir/file.py -> /C:/dir/file.py.
    if parsed.netloc:
        path = f"//{parsed.netloc}{path}"
    elif len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path)


RequestHandler = Callable[[dict[str, Any]], Awaitable[Any]]
NotificationHandler = Callable[[dict[str, Any]], Awaitable[None]]


class LSPBaseProtocol:
    """Bidirectional JSON-RPC transport over a reader/writer pair."""

    def __init__(
        self,
        reader: Any,
        writer: Any,
        *,
        timeout: float = 30.0,
        max_frame_bytes: int = MAX_FRAME_BYTES,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.timeout = timeout
        self._parser = FrameParser(max_bytes=max_frame_bytes)
        self._write_lock = asyncio.Lock()
        self._pending: dict[Any, asyncio.Future[Any]] = {}
        self._next_id = _OUTBOUND_ID_BASE
        self._server_capabilities: dict[str, Any] = {}
        self._request_handlers: dict[str, RequestHandler] = {}
        self._notification_handlers: dict[str, NotificationHandler] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._reader_task: asyncio.Task[Any] | None = None
        self._closed = False

    # -- lifecycle -----------------------------------------------------

    def start_reader(self) -> None:
        """Spawn the background read loop (idempotent)."""
        if self._reader_task is None or self._reader_task.done():
            self._reader_task = asyncio.create_task(self._read_loop())

    async def stop_reader(self) -> None:
        """Cancel the read loop and fail any in-flight requests."""
        self._closed = True
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._reader_task = None
        self._fail_pending(ConnectionError("LSP transport stopped"))

    async def _read_loop(self) -> None:
        while not self._closed:
            try:
                data = await self.reader.read(65536)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - transport death
                logger.debug("LSP reader error: %s", exc)
                break
            if not data:
                break
            if not isinstance(data, (bytes, bytearray)):
                # A non-stream reader (e.g. a test double) yields non-bytes.
                break
            try:
                messages = self._parser.feed(data)
            except ProtocolError as exc:
                # Drop the poisoned buffer so the next frame starts clean.
                self._parser = FrameParser()
                logger.error("LSP framing error: %s", exc)
                continue
            for message in messages:
                await self.dispatch(message)
        self._closed = True
        self._fail_pending(ConnectionError("LSP server disconnected"))

    def _fail_pending(self, exc: BaseException) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    # -- outbound ------------------------------------------------------

    def supports(self, method: str) -> bool:
        """True when the server advertised the capability for ``method``."""
        if not self._server_capabilities:
            # Nothing negotiated yet - do not block the caller.
            return True
        capability = _METHOD_CAPABILITIES.get(method)
        if capability is None:
            return True
        value = self._server_capabilities.get(capability)
        if value is None:
            return False
        if isinstance(value, bool):
            return value
        # A capability may be an options object (even an empty one).
        return True

    def set_server_capabilities(self, capabilities: Mapping[str, Any]) -> None:
        self._server_capabilities = dict(capabilities)

    @property
    def server_capabilities(self) -> dict[str, Any]:
        return self._server_capabilities

    @property
    def request_count(self) -> int:
        """Number of outbound requests sent on this connection."""
        return self._next_id - _OUTBOUND_ID_BASE

    @property
    def pending_requests(self) -> dict[Any, asyncio.Future[Any]]:
        """In-flight outbound requests keyed by id (read-only view)."""
        return self._pending

    async def send_request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        check_capability: bool = True,
    ) -> Any:
        """Send a request and await its response, registering the future first."""
        if check_capability and not self.supports(method):
            raise UnsupportedMethodError(method)
        if self.writer is None:
            raise ConnectionError("LSP server not running")

        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        # Register before writing: a fast reply must find the future.
        self._pending[request_id] = future
        message = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": dict(params or {}),
        }
        try:
            await self._write(message)
            return await asyncio.wait_for(future, timeout=self.timeout)
        except TimeoutError:
            raise TimeoutError(f"LSP request {method} timed out") from None
        finally:
            self._pending.pop(request_id, None)

    async def send_notification(
        self, method: str, params: Mapping[str, Any] | None = None
    ) -> None:
        await self._write(
            {"jsonrpc": "2.0", "method": method, "params": dict(params or {})}
        )

    async def send_response(self, request_id: Any, result: Any) -> None:
        await self._write(success_response(request_id, result))

    async def send_error(
        self, request_id: Any, code: int, message: str, data: Any = None
    ) -> None:
        await self._write(error_response(request_id, code, message, data))

    async def _write(self, message: Mapping[str, Any]) -> None:
        if self.writer is None:
            return
        async with self._write_lock:
            self.writer.write(encode_frame(message))
            await self.writer.drain()

    # -- inbound -------------------------------------------------------

    def register_request_handler(self, method: str, handler: RequestHandler) -> None:
        self._request_handlers[method] = handler

    def register_notification_handler(
        self, method: str, handler: NotificationHandler
    ) -> None:
        self._notification_handlers[method] = handler

    async def dispatch(self, message: dict[str, Any]) -> None:
        """Route one decoded JSON-RPC message."""
        if is_response(message):
            self._resolve_response(message)
            return
        if is_request(message):
            self._track(self._handle_request(message))
            return
        if is_notification(message):
            self._track(self._handle_notification(message))
            return
        await self.send_error(message.get("id"), INVALID_REQUEST, "invalid JSON-RPC")

    def _resolve_response(self, message: dict[str, Any]) -> None:
        future = self._pending.get(message.get("id"))
        if future is None or future.done():
            logger.debug("LSP response for unknown id %r", message.get("id"))
            return
        error = message.get("error")
        if error:
            future.set_exception(
                JSONRPCError(
                    int(error.get("code", INTERNAL_ERROR)),
                    str(error.get("message", "JSON-RPC error")),
                    error.get("data"),
                )
            )
        else:
            future.set_result(message.get("result"))

    async def _handle_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params") or {}
        handler = self._request_handlers.get(method)
        if handler is None:
            await self.send_error(
                request_id, -32601, f"unhandled server request: {method}"
            )
            return
        try:
            result = await handler(params)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never drop the reply
            logger.exception("LSP server request %s failed", method)
            await self.send_error(request_id, INTERNAL_ERROR, str(exc))
            return
        await self.send_response(request_id, result)

    async def _handle_notification(self, message: dict[str, Any]) -> None:
        method = str(message.get("method") or "")
        handler = self._notification_handlers.get(method)
        if handler is None:
            return
        try:
            await handler(message.get("params") or {})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - notifications have no reply
            logger.exception("LSP notification %s failed", method)

    def _track(self, awaitable: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(awaitable)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
