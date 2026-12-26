"""ACP server: JSON-RPC 2.0 over a Content-Length stdio transport (P-30, P-44).

Implements the **agent** side of the Agent Client Protocol: an editor
(Zed and other ACP hosts) launches ``orya acp`` and drives sessions over
stdin/stdout. The transport is shared with LSP, so framing lives in
:mod:`app.acp.protocol` and never uses newline-delimited JSON.

Since P-44 each session carries its own agent mode (``build``/``plan``/
``architect``) advertised through ``availableModes`` and switched by
``session/set_mode``. It is kept distinct from the permission policy and
the model tier; read-only modes are enforced by the adapter and policy.

The read loop stays responsive while a prompt runs: requests are handled
in their own tasks, which lets the host answer an outbound
``session/request_permission`` (or a ``terminal/*`` callback) and send
``session/cancel`` mid-turn. Server→client requests are correlated by id
and never confused with responses (the LSP §23.3 bug).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from app.acp.adapter import (
    ACPSessionAdapter,
    default_adapter_factory,
    extract_prompt_text,
)
from app.acp.metrics import count_session
from app.acp.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    FrameParser,
    ProtocolError,
    encode_frame,
    error_response,
    is_notification,
    is_request,
    is_response,
    success_response,
)
from app.core.agent_modes import (
    DEFAULT_AGENT_MODE,
    modes_info,
    normalize_agent_mode,
)
from app.core.observability.sdk import AGENT_VERSION
from app.core.observability.spans import emit_span

logger = logging.getLogger(__name__)

#: ACP protocol version advertised in ``initialize``.
PROTOCOL_VERSION = 1

#: First id used for agent→client requests (kept away from host ids).
_OUTBOUND_ID_BASE = 10_000_000

#: Maximum time ``session/cancel`` waits for the turn to unwind.
CANCEL_TIMEOUT_S = 0.5

#: Legacy ACP mode ids accepted by ``session/set_mode`` (P-44).
_LEGACY_MODE_ALIASES: dict[str, str] = {
    "default": DEFAULT_AGENT_MODE,
    "accept_edits": DEFAULT_AGENT_MODE,
}

AdapterFactory = Callable[..., Awaitable[ACPSessionAdapter]]


class RpcError(Exception):
    """JSON-RPC error raised by a method handler."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ClientCallError(RuntimeError):
    """An outbound agent→client JSON-RPC request failed or timed out."""


def available_modes() -> list[dict[str, str]]:
    """Build the ACP ``availableModes`` list from the canonical mode info (P-44).

    ACP expects ``name`` where :func:`app.core.agent_modes.modes_info`
    provides ``label``; internal metadata (``read_only``) stays out of the
    wire payload.
    """
    return [
        {
            "id": str(info["id"]),
            "name": str(info["label"]),
            "description": str(info["description"]),
        }
        for info in modes_info()
    ]


def resolve_mode(value: Any) -> str:
    """Validate an ACP ``modeId`` and map legacy aliases onto agent modes.

    Raises ``RpcError(INVALID_PARAMS)`` for unknown ids instead of silently
    falling back to the permissive ``build`` mode.
    """
    raw = str(value or "").strip().lower()
    resolved = _LEGACY_MODE_ALIASES.get(raw, raw)
    try:
        return normalize_agent_mode(resolved)
    except ValueError as exc:
        raise RpcError(INVALID_PARAMS, str(exc)) from exc


class ACPServer:
    """One ACP connection over a duck-typed reader/writer pair."""

    def __init__(
        self,
        reader: Any,
        writer: Any,
        *,
        adapter_factory: AdapterFactory | None = None,
        default_cwd: str | Path | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._adapter_factory = adapter_factory or default_adapter_factory
        self._default_cwd = str(default_cwd) if default_cwd else str(Path.cwd())
        self._parser = FrameParser()
        self._pending: dict[Any, asyncio.Future[dict[str, Any]]] = {}
        self._next_outbound_id = _OUTBOUND_ID_BASE
        self._write_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._adapters: dict[str, ACPSessionAdapter] = {}
        self._active_prompts: dict[str, asyncio.Task[Any]] = {}
        self._client_capabilities: dict[str, Any] = {}
        self._session_modes: dict[str, str] = {}

    # -- lifecycle -----------------------------------------------------

    async def run(self) -> None:
        """Serve frames until EOF, then shut the session resources down."""
        try:
            while True:
                data = await self._reader.read(65536)
                if not data:
                    break
                try:
                    messages = self._parser.feed(data)
                except ProtocolError as exc:
                    # Drop the poisoned buffer so the next read starts clean.
                    self._parser = FrameParser()
                    await self._send(error_response(None, PARSE_ERROR, str(exc)))
                    continue
                for message in messages:
                    await self._route(message)
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        """Cancel in-flight work and close every session adapter."""
        tasks = [task for task in self._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for adapter in list(self._adapters.values()):
            await adapter.close()
        self._adapters.clear()
        self._active_prompts.clear()
        self._session_modes.clear()

    # -- transport -----------------------------------------------------

    async def _send(self, message: Mapping[str, Any]) -> None:
        async with self._write_lock:
            self._writer.write(encode_frame(dict(message)))
            await self._writer.drain()

    async def _notify(self, method: str, params: Mapping[str, Any]) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": dict(params)})

    def _track(self, awaitable: Awaitable[Any]) -> None:
        task = asyncio.create_task(awaitable)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _route(self, message: dict[str, Any]) -> None:
        if is_response(message):
            future = self._pending.pop(message.get("id"), None)
            if future is not None and not future.done():
                future.set_result(message)
            return
        if is_request(message):
            self._track(self._handle_request(message))
            return
        if is_notification(message):
            self._track(self._handle_notification(message))
            return
        await self._send(
            error_response(message.get("id"), INVALID_REQUEST, "invalid JSON-RPC")
        )

    async def _handle_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params") or {}
        try:
            result = await self._dispatch_request(method, params)
        except RpcError as exc:
            await self._send(error_response(request_id, exc.code, exc.message))
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never crash the connection
            logger.exception("ACP request %s failed", method)
            await self._send(error_response(request_id, INTERNAL_ERROR, str(exc)))
            return
        await self._send(success_response(request_id, result))

    async def _handle_notification(self, message: dict[str, Any]) -> None:
        method = str(message.get("method") or "")
        params = message.get("params") or {}
        try:
            if method == "session/cancel":
                await self._cancel(params)
        except Exception:  # noqa: BLE001 - notifications have no reply
            logger.exception("ACP notification %s failed", method)

    # -- outbound requests (agent → client) ----------------------------

    async def call_client(
        self, method: str, params: Mapping[str, Any], timeout: float = 30.0
    ) -> Any:
        """Send a JSON-RPC request to the host and await its response."""
        request_id = self._next_outbound_id
        self._next_outbound_id += 1
        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[request_id] = future
        try:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": dict(params),
                }
            )
            response = await asyncio.wait_for(future, timeout=timeout)
        except TimeoutError as exc:
            raise ClientCallError(f"{method} timed out") from exc
        finally:
            self._pending.pop(request_id, None)
        if "error" in response:
            raise ClientCallError(f"{method} failed: {response['error']}")
        return response.get("result")

    # -- dispatch ------------------------------------------------------

    async def _dispatch_request(self, method: str, params: Mapping[str, Any]) -> Any:
        if method == "initialize":
            return self._initialize(params)
        if method == "session/new":
            return await self._new_session(params, count=True)
        if method == "session/load":
            return await self._new_session(params, count=False)
        if method == "session/prompt":
            return await self._serve_prompt(params)
        if method == "session/set_mode":
            return await self._set_mode(params)
        raise RpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        capabilities = params.get("clientCapabilities")
        self._client_capabilities = (
            dict(capabilities) if isinstance(capabilities, Mapping) else {}
        )
        for adapter in self._adapters.values():
            setter = getattr(adapter, "set_client_capabilities", None)
            if setter is not None:
                setter(self._client_capabilities)
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {
                    "image": False,
                    "audio": False,
                    "embed": True,
                    "embeddedContext": True,
                },
                "meta": {},
            },
            "authMethods": [],
            "serverInfo": {"name": "OryaAgent", "version": AGENT_VERSION},
        }

    def _modes_payload(self, session_id: str) -> dict[str, Any]:
        """Build the ACP ``modes`` object for one session (P-44)."""
        return {
            "currentModeId": self._session_modes.get(session_id, DEFAULT_AGENT_MODE),
            "availableModes": available_modes(),
        }

    async def _new_session(
        self, params: Mapping[str, Any], *, count: bool
    ) -> dict[str, Any]:
        requested = str(params.get("sessionId") or "").strip()
        session_id = requested if (not count and requested) else str(uuid.uuid4())
        if session_id in self._adapters:
            await self._emit_mode(session_id)
            return {"sessionId": session_id, "modes": self._modes_payload(session_id)}
        cwd = params.get("cwd") or self._default_cwd
        servers = params.get("mcpServers") or ()
        try:
            adapter = await self._adapter_factory(
                session_id=session_id,
                cwd=cwd,
                host_servers=servers,
                client_call=self.call_client,
            )
        except ValueError as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from exc
        self._adapters[session_id] = adapter
        self._session_modes[session_id] = DEFAULT_AGENT_MODE
        setter = getattr(adapter, "set_client_capabilities", None)
        if setter is not None:
            setter(self._client_capabilities)
        if count:
            count_session()
            emit_span(
                span_type="acp.session",
                name="acp.session",
                attributes={
                    "acp.session_id": session_id,
                    "acp.cwd": str(cwd),
                },
            )
        await self._emit_mode(session_id)
        return {"sessionId": session_id, "modes": self._modes_payload(session_id)}

    async def _emit_mode(self, session_id: str) -> None:
        """Emit the ACP ``current_mode`` notification for one session."""
        await self._notify(
            "session/update",
            {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "current_mode",
                    "currentModeId": self._session_modes.get(
                        session_id, DEFAULT_AGENT_MODE
                    ),
                },
            },
        )

    async def _set_mode(self, params: Mapping[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("sessionId") or "")
        if session_id not in self._adapters:
            raise RpcError(INVALID_PARAMS, f"unknown session: {session_id}")
        resolved = resolve_mode(params.get("modeId") or params.get("mode"))
        self._session_modes[session_id] = resolved
        adapter = self._adapters[session_id]
        setter = getattr(adapter, "set_agent_mode", None)
        if setter is not None:
            setter(resolved)
        await self._emit_mode(session_id)
        return {}

    async def _serve_prompt(self, params: Mapping[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("sessionId") or "")
        adapter = self._adapters.get(session_id)
        if adapter is None:
            raise RpcError(INVALID_PARAMS, f"unknown session: {session_id}")
        text = extract_prompt_text(params.get("prompt"))
        if not text.strip():
            raise RpcError(INVALID_PARAMS, "prompt is empty")
        task = asyncio.current_task()
        if task is not None:
            self._active_prompts[session_id] = task
        stop_reason = "end_turn"
        stream = adapter.prompt(text)
        try:
            async for update in stream:
                if update.get("sessionUpdate") == "done":
                    stop_reason = str(update.get("stopReason") or "end_turn")
                    continue
                await self._notify(
                    "session/update",
                    {"sessionId": session_id, "update": update},
                )
        except asyncio.CancelledError:
            stop_reason = "cancelled"
        except Exception as exc:  # noqa: BLE001 - no host error banner
            logger.exception("ACP prompt failed (session=%s)", session_id)
            await self._notify(
                "session/update",
                {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {
                            "type": "text",
                            "text": f"Turn failed: {exc}",
                        },
                    },
                },
            )
            stop_reason = "refusal"
        finally:
            if self._active_prompts.get(session_id) is task:
                self._active_prompts.pop(session_id, None)
            try:
                await stream.aclose()
            except (Exception, asyncio.CancelledError):  # noqa: BLE001
                pass
        return {"stopReason": stop_reason}

    async def _cancel(self, params: Mapping[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        task = self._active_prompts.get(session_id)
        if task is None:
            return
        task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.shield(asyncio.gather(task, return_exceptions=True)),
                timeout=CANCEL_TIMEOUT_S,
            )
        except TimeoutError:
            logger.debug("ACP cancel timed out for session %s", session_id)


class _StdinReader:
    """Blocking stdin reads moved off the event loop."""

    async def read(self, size: int) -> bytes:
        try:
            return await asyncio.to_thread(sys.stdin.buffer.read1, size)
        except (OSError, ValueError):
            return b""


class _StdoutWriter:
    """Write protocol frames on stdout; diagnostics go to stderr."""

    def write(self, data: bytes) -> None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    async def drain(self) -> None:
        await asyncio.to_thread(sys.stdout.buffer.flush)


async def serve_stdio(
    cwd: str | Path | None = None,
    *,
    reader: Any = None,
    writer: Any = None,
    adapter_factory: AdapterFactory | None = None,
) -> None:
    """Run the ACP server over stdio (or injected in-memory streams)."""
    if reader is None or writer is None:
        reader = _StdinReader()
        writer = _StdoutWriter()
    server = ACPServer(
        reader,
        writer,
        adapter_factory=adapter_factory,
        default_cwd=cwd,
    )
    await server.run()
