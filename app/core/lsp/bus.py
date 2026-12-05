"""LSP bus + 19 language configs + native code-intelligence tools (P-31/P-32).

The transport speaks real LSP framing (``Content-Length`` via
:class:`app.core.lsp.protocol.LSPBaseProtocol`), handles server -> client
requests, push diagnostics and ``didOpen``/``didChange``/``didSave`` sync.
P-32 makes ``app.core.lsp.config.LANGUAGE_LSP_CONFIGS`` the only source of
server definitions and delegates lifecycle to ``app.core.lsp.registry``.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.core.lsp.config import LANGUAGE_LSP_CONFIGS
from app.core.lsp.diagnostics import DiagnosticsStore
from app.core.lsp.protocol import (
    JSONRPCError,
    LSPBaseProtocol,
    UnsupportedMethodError,
    path_to_uri,
    uri_to_path,
)
from app.core.lsp.registry import LSPRegistry
from app.core.observability.spans import timed_span

logger = logging.getLogger(__name__)

#: Maximum number of tracked documents re-opened after a (re)start.
_REOPEN_LIMIT = 100

#: Client capabilities advertised to every language server (P-31).
_CLIENT_CAPABILITIES: dict[str, Any] = {
    "workspace": {
        "applyEdit": True,
        "workspaceEdit": {"documentChanges": True},
        "symbol": {"symbolKind": {"valueSet": list(range(1, 27))}},
        "configuration": True,
        "didChangeWatchedFiles": {"dynamicRegistration": True},
        "workspaceFolders": True,
    },
    "textDocument": {
        "synchronization": {
            "dynamicRegistration": True,
            "willSave": False,
            "willSaveWaitUntil": False,
            "didSave": True,
        },
        "hover": {"contentFormat": ["markdown", "plaintext"]},
        "definition": {"linkSupport": True},
        "references": {},
        "rename": {"prepareSupport": True},
        "codeAction": {
            "codeActionLiteralSupport": {
                "codeActionKind": {
                    "valueSet": [
                        "quickfix",
                        "refactor",
                        "refactor.extract",
                        "refactor.inline",
                        "refactor.rewrite",
                        "source",
                        "source.organizeImports",
                        "source.fixAll",
                    ]
                }
            }
        },
        "diagnostic": {"dynamicRegistration": True},
        "publishDiagnostics": {
            "relatedInformation": True,
            "versionSupport": False,
        },
        "formatting": {"dynamicRegistration": True},
        "rangeFormatting": {"dynamicRegistration": True},
    },
    "window": {"workDoneProgress": True},
}


class LSPServerConfig(BaseModel):
    """Runtime view of a :class:`LanguageLSPConfig` (P-32)."""

    language: str
    server_name: str = ""
    command: list[str]
    init_options: dict[str, Any] = {}
    file_extensions: list[str] = []
    workspace_args: list[str] = []
    workspace_root: Path | None = None
    env: dict[str, str] = {}
    timeout: int = 30
    max_restarts: int = 3
    restart_delay: int = 5

    def get_command_with_args(self, workspace_root: Path) -> list[str]:
        """Build the command from the single-source-of-truth config entries."""
        cmd = list(self.command)
        cmd.extend(
            arg.replace("{workspace}", str(workspace_root)).replace("/", os.sep)
            for arg in self.workspace_args
        )
        return cmd

    @classmethod
    def from_language_config(cls, language: str, config: Any) -> LSPServerConfig:
        """Convert a ``LanguageLSPConfig`` into a runtime server config."""
        return cls(
            language=language,
            server_name=config.server_name,
            command=list(config.command),
            init_options=copy.deepcopy(config.init_options),
            file_extensions=list(config.file_extensions),
            workspace_args=list(config.workspace_args),
            env=dict(config.env_vars),
            timeout=config.timeout,
            max_restarts=config.max_restarts,
            restart_delay=config.restart_delay,
        )


def _iter_workspace_edits(edit: dict[str, Any]):
    """Yield ``(uri, edits)`` pairs from a WorkspaceEdit."""
    changes = edit.get("changes") or {}
    for uri, edits in changes.items():
        yield uri, edits or []
    for document_change in edit.get("documentChanges") or []:
        text_document = document_change.get("textDocument") or {}
        uri = text_document.get("uri")
        if uri and "edits" in document_change:
            yield uri, document_change.get("edits") or []


def _position_offset(text: str, position: dict[str, Any]) -> int:
    """Convert an LSP ``Position`` to a Python string offset (``\\n`` based)."""
    line = int(position.get("line", 0))
    character = int(position.get("character", 0))
    lines = text.split("\n")
    line = max(0, min(line, len(lines) - 1))
    prefix = sum(len(lines[index]) + 1 for index in range(line))
    return prefix + min(character, len(lines[line]))


def apply_text_edits(text: str, edits: list[dict[str, Any]]) -> str:
    """Apply LSP ``TextEdit`` objects to ``text`` in reverse offset order."""
    prepared: list[tuple[int, int, str]] = []
    for edit in edits:
        if "range" not in edit:
            # Whole-document replacement (some servers emit no range).
            prepared.append((0, len(text), str(edit.get("newText", ""))))
            continue
        range_ = edit["range"]
        start = _position_offset(text, range_.get("start", {}))
        end = _position_offset(text, range_.get("end", {}))
        prepared.append((start, end, str(edit.get("newText", ""))))
    for start, end, new_text in sorted(
        prepared, key=lambda item: item[0], reverse=True
    ):
        text = text[:start] + new_text + text[end:]
    return text


class DiagnosticsMergeMixin:
    """Merge pull and push diagnostics by ``(source, range, message)``."""

    @staticmethod
    def _key(diagnostic: dict[str, Any]) -> tuple[Any, ...]:
        return (
            diagnostic.get("source"),
            diagnostic.get("code"),
            str(diagnostic.get("range")),
            diagnostic.get("message"),
        )

    @classmethod
    def merge(
        cls,
        pulled: list[dict[str, Any]],
        pushed: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        seen = {cls._key(item) for item in pulled}
        merged = list(pulled)
        for item in pushed:
            if cls._key(item) not in seen:
                merged.append(item)
                seen.add(cls._key(item))
        return merged


class LSPClient(DiagnosticsMergeMixin):
    """LSP client for JSON-RPC communication over a real LSP transport."""

    def __init__(self, config: LSPServerConfig):
        self.config = config
        self.process: asyncio.subprocess.Process | None = None
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.is_running = False
        self.restart_count = 0
        self.workspace_root: Path | None = None

        self._protocol: LSPBaseProtocol | None = None
        self.diagnostics_store = DiagnosticsStore()
        self.opened_files: dict[str, str] = {}
        self._versions: dict[str, int] = {}

    # -- compatibility helpers (pre-P-31 attribute names) --------------

    @property
    def request_id(self) -> int:
        return self._protocol.request_count if self._protocol else 0

    @property
    def pending_requests(self) -> dict[Any, Any]:
        return self._protocol._pending if self._protocol else {}

    # -- lifecycle -----------------------------------------------------

    async def start(self, workspace_root: Path) -> None:
        """Start LSP server process."""
        if self.is_running:
            return

        self.workspace_root = Path(workspace_root)
        try:
            env = os.environ.copy()
            env.update(
                {
                    key: value.replace("{workspace}", str(self.workspace_root))
                    for key, value in self.config.env.items()
                }
            )

            cmd = self.config.get_command_with_args(self.workspace_root)
            logger.info(
                "Starting LSP server for %s: %s",
                self.config.language,
                " ".join(cmd),
            )

            self.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self.workspace_root,
            )

            await self._attach(self.process.stdout, self.process.stdin)
            await self._initialize(self.workspace_root)

            logger.info("LSP server for %s started successfully", self.config.language)

        except Exception as exc:
            logger.error(
                "Failed to start LSP server for %s: %s", self.config.language, exc
            )
            await self.stop()
            raise

    async def attach(self, reader: Any, writer: Any, workspace_root: Path) -> None:
        """Attach to an existing reader/writer pair (used by transport tests)."""
        self.workspace_root = Path(workspace_root)
        await self._attach(reader, writer)
        await self._initialize(self.workspace_root)

    async def _attach(self, reader: Any, writer: Any) -> None:
        self.reader = reader
        self.writer = writer
        protocol = LSPBaseProtocol(reader, writer, timeout=self.config.timeout)
        self._register_handlers(protocol)
        self._protocol = protocol
        self.is_running = True
        protocol.start_reader()

    async def stop(self) -> None:
        """Stop LSP server process."""
        if not self.is_running and self._protocol is None and self.process is None:
            return

        protocol = self._protocol
        try:
            if protocol is not None and self.writer is not None:
                try:
                    await asyncio.wait_for(
                        protocol.send_request("shutdown", {}), timeout=1.0
                    )
                    await protocol.send_notification("exit", {})
                except Exception:  # noqa: BLE001 - best-effort shutdown
                    pass
        finally:
            if protocol is not None:
                await protocol.stop_reader()
            if self.process is not None:
                try:
                    self.process.terminate()
                    try:
                        await asyncio.wait_for(self.process.wait(), timeout=5)
                    except TimeoutError:
                        self.process.kill()
                        await self.process.wait()
                except Exception:  # noqa: BLE001 - already exited
                    pass
            self.is_running = False
            self.process = None
            self.reader = None
            self.writer = None
            self._protocol = None

    async def restart(self, workspace_root: Path) -> bool:
        """Restart LSP server."""
        if self.restart_count >= self.config.max_restarts:
            logger.error(
                "Max restarts (%s) exceeded for %s",
                self.config.max_restarts,
                self.config.language,
            )
            return False

        self.restart_count += 1

        logger.info(
            "Restarting LSP server for %s (attempt %s)",
            self.config.language,
            self.restart_count,
        )

        await self.stop()
        await asyncio.sleep(self.config.restart_delay)

        try:
            await self.start(workspace_root)
            return True
        except Exception as exc:
            logger.error("Failed to restart LSP server: %s", exc)
            return False

    # -- initialisation / capabilities ---------------------------------

    async def _initialize(self, workspace_root: Path) -> dict[str, Any]:
        """Initialize LSP server and re-open previously tracked documents."""
        if self._protocol is None:
            raise RuntimeError("LSP protocol not started")

        root = Path(workspace_root)
        init_result = await self._protocol.send_request(
            "initialize",
            {
                "processId": os.getpid(),
                "clientInfo": {"name": "OryaAgent", "version": "1.0.0"},
                "rootUri": root.as_uri(),
                "rootPath": str(root),
                "workspaceFolders": [{"uri": root.as_uri(), "name": root.name}],
                "capabilities": _CLIENT_CAPABILITIES,
                "initializationOptions": self.config.init_options,
            },
            check_capability=False,
        )

        result = init_result if isinstance(init_result, dict) else {}
        self._protocol.set_server_capabilities(result.get("capabilities") or {})
        await self._protocol.send_notification("initialized", {})

        await self._reopen_tracked()
        return result

    def supports(self, method: str) -> bool:
        """True when the server advertised the capability for ``method``."""
        return self._protocol.supports(method) if self._protocol else True

    async def _reopen_tracked(self) -> None:
        """Re-send ``didOpen`` for tracked files after a (re)start."""
        if self._protocol is None:
            return
        for uri, text in list(self.opened_files.items())[:_REOPEN_LIMIT]:
            path = uri_to_path(uri)
            self._versions[uri] = self._versions.get(uri, 0) + 1
            await self._protocol.send_notification(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": self.config.language,
                        "version": self._versions[uri],
                        "text": text,
                    }
                },
            )
            logger.debug("Re-opened %s after (re)start", path)

    # -- server -> client handlers -------------------------------------

    def _register_handlers(self, protocol: LSPBaseProtocol) -> None:
        protocol.register_request_handler("workspace/applyEdit", self._on_apply_edit)
        protocol.register_request_handler(
            "workspace/configuration", self._on_configuration
        )
        protocol.register_request_handler(
            "client/registerCapability", self._on_null_request
        )
        protocol.register_request_handler(
            "window/workDoneProgress/create", self._on_null_request
        )
        protocol.register_notification_handler(
            "textDocument/publishDiagnostics", self._on_publish_diagnostics
        )
        protocol.register_notification_handler(
            "window/logMessage", self._on_log_message
        )

    async def _on_null_request(self, params: dict[str, Any]) -> None:
        return None

    async def _on_configuration(self, params: dict[str, Any]) -> list[Any]:
        values: list[Any] = []
        for item in params.get("items") or []:
            section = item.get("section")
            values.append(self._lookup_option(section))
        return values

    def _lookup_option(self, section: str | None) -> Any:
        if not section:
            return self.config.init_options
        value: Any = self.config.init_options
        for part in section.split("."):
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return {}
        return value

    async def _on_apply_edit(self, params: dict[str, Any]) -> dict[str, Any]:
        edit = params.get("edit") or {}
        return await self.apply_workspace_edit(edit)

    async def _on_publish_diagnostics(self, params: dict[str, Any]) -> None:
        self.diagnostics_store.publish(params)

    async def _on_log_message(self, params: dict[str, Any]) -> None:
        message = params.get("message", "")
        if message:
            logger.debug("LSP[%s]: %s", self.config.language, message)

    async def apply_workspace_edit(self, edit: dict[str, Any]) -> dict[str, Any]:
        """Apply a server-issued WorkspaceEdit atomically."""
        from app.tools._validators import validate_path
        from app.tools.write import _write_atomic

        try:
            for uri, edits in _iter_workspace_edits(edit):
                path = validate_path(uri_to_path(uri))
                text = await asyncio.to_thread(
                    lambda p=path: p.read_bytes().decode("utf-8")
                )
                updated = apply_text_edits(text, edits)
                await asyncio.to_thread(_write_atomic, path, updated)
                if uri in self.opened_files:
                    self.opened_files[uri] = updated
                    self._versions[uri] = self._versions.get(uri, 0) + 1
        except Exception as exc:  # noqa: BLE001 - report, never crash
            logger.error("applyEdit failed: %s", exc)
            return {"applied": False, "failureReason": str(exc)}
        return {"applied": True}

    # -- document synchronisation --------------------------------------

    async def ensure_open(self, file_path: Path) -> None:
        """Open the document on the server if it is not open yet."""
        if self._protocol is None:
            return
        uri = path_to_uri(file_path)
        if uri in self.opened_files:
            return
        try:
            text = await asyncio.to_thread(
                lambda p=file_path: p.read_bytes().decode("utf-8")
            )
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Cannot open %s for LSP: %s", file_path, exc)
            return
        self._versions[uri] = self._versions.get(uri, 0) + 1
        self.opened_files[uri] = text
        await self._protocol.send_notification(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": uri,
                    "languageId": self.config.language,
                    "version": self._versions[uri],
                    "text": text,
                }
            },
        )

    async def did_open(self, file_path: Path, text: str) -> None:
        """Send textDocument/didOpen notification."""
        if self._protocol is None:
            return
        uri = path_to_uri(file_path)
        self._versions[uri] = self._versions.get(uri, 0) + 1
        self.opened_files[uri] = text
        await self._protocol.send_notification(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": uri,
                    "languageId": self.config.language,
                    "version": self._versions[uri],
                    "text": text,
                }
            },
        )

    async def did_change(
        self, file_path: Path, content_changes: list[dict[str, Any]]
    ) -> None:
        """Send textDocument/didChange notification."""
        if self._protocol is None:
            return
        uri = path_to_uri(file_path)
        self._versions[uri] = self._versions.get(uri, 0) + 1
        await self._protocol.send_notification(
            "textDocument/didChange",
            {
                "textDocument": {"uri": uri, "version": self._versions[uri]},
                "contentChanges": content_changes,
            },
        )

    async def did_save(self, file_path: Path, text: str | None = None) -> None:
        """Send textDocument/didSave notification."""
        if self._protocol is None:
            return
        uri = path_to_uri(file_path)
        if text is not None:
            self.opened_files[uri] = text
        await self._protocol.send_notification(
            "textDocument/didSave", {"textDocument": {"uri": uri}}
        )

    async def did_close(self, file_path: Path) -> None:
        """Send textDocument/didClose notification."""
        if self._protocol is None:
            return
        uri = path_to_uri(file_path)
        self.opened_files.pop(uri, None)
        self.diagnostics_store.clear(uri)
        await self._protocol.send_notification(
            "textDocument/didClose", {"textDocument": {"uri": uri}}
        )

    async def notify_file_saved(self, file_path: Path) -> None:
        """Sync a file edited outside LSP: full didChange + didSave."""
        if not self.is_running or self._protocol is None:
            return
        uri = path_to_uri(file_path)
        if uri not in self.opened_files:
            return
        try:
            text = await asyncio.to_thread(
                lambda p=file_path: p.read_bytes().decode("utf-8")
            )
        except (OSError, UnicodeDecodeError):
            return
        await self.did_change(file_path, [{"text": text}])
        await self.did_save(file_path, text)

    # -- requests ------------------------------------------------------

    async def _send_request(self, method: str, params: dict[str, Any]) -> Any:
        if self._protocol is None:
            raise RuntimeError("LSP server not running")
        with timed_span(
            span_type="lsp.call",
            name=f"lsp.call:{method}",
            attributes={
                "lsp.language": self.config.language,
                "lsp.method": method,
                "lsp.server": self.config.server_name,
            },
        ) as span:
            try:
                return await self._protocol.send_request(method, params)
            except Exception as exc:  # noqa: BLE001 - span status, then re-raise
                span["status"] = "error"
                span["lsp.error"] = type(exc).__name__
                raise

    async def _send_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._protocol is None:
            return
        await self._protocol.send_notification(method, params)

    async def hover(self, file_path: Path, position: dict[str, int]) -> Any:
        """Send textDocument/hover request."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/hover",
            {"textDocument": {"uri": path_to_uri(file_path)}, "position": position},
        )

    async def definition(self, file_path: Path, position: dict[str, int]) -> Any:
        """Send textDocument/definition request."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/definition",
            {"textDocument": {"uri": path_to_uri(file_path)}, "position": position},
        )

    async def references(
        self, file_path: Path, position: dict[str, int], context: dict[str, Any]
    ) -> Any:
        """Send textDocument/references request."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/references",
            {
                "textDocument": {"uri": path_to_uri(file_path)},
                "position": position,
                "context": context,
            },
        )

    async def symbol_search(self, query: str, limit: int = 10) -> Any:
        """Send workspace/symbol request."""
        return await self._send_request(
            "workspace/symbol", {"query": query, "limit": limit}
        )

    async def rename(
        self, file_path: Path, position: dict[str, int], new_name: str
    ) -> Any:
        """Send textDocument/rename request."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/rename",
            {
                "textDocument": {"uri": path_to_uri(file_path)},
                "position": position,
                "newName": new_name,
            },
        )

    async def diagnostics(self, file_path: Path) -> list[dict[str, Any]]:
        """Return pull diagnostics merged with the push cache."""
        await self.ensure_open(file_path)
        uri = path_to_uri(file_path)
        pushed = self.diagnostics_store.get(uri)
        if not self.supports("textDocument/diagnostic"):
            return pushed
        try:
            result = await self._send_request(
                "textDocument/diagnostic",
                {"textDocument": {"uri": uri}},
            )
        except (UnsupportedMethodError, JSONRPCError, TimeoutError) as exc:
            logger.debug("pull diagnostics unavailable for %s: %s", uri, exc)
            return pushed
        return self.merge(_extract_diagnostics(result), pushed)

    async def wait_for_diagnostics(
        self, file_path: Path, timeout: float = 10.0
    ) -> list[dict[str, Any]]:
        """Open the document and wait for its first push diagnostics."""
        await self.ensure_open(file_path)
        return await self.diagnostics_store.wait(
            path_to_uri(file_path), timeout=timeout
        )

    async def code_action(self, file_path: Path, range: dict[str, Any]) -> Any:
        """Send textDocument/codeAction request."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/codeAction",
            {
                "textDocument": {"uri": path_to_uri(file_path)},
                "range": range,
                "context": {"diagnostics": []},
            },
        )

    async def formatting(
        self, file_path: Path, options: dict[str, Any] | None = None
    ) -> Any:
        """P-32: ``textDocument/formatting`` (full document)."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/formatting",
            {
                "textDocument": {"uri": path_to_uri(file_path)},
                "options": options or {"tabSize": 4, "insertSpaces": True},
            },
        )

    async def range_formatting(self, file_path: Path, range: dict[str, Any]) -> Any:
        """P-32: ``textDocument/rangeFormatting``."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/rangeFormatting",
            {
                "textDocument": {"uri": path_to_uri(file_path)},
                "range": range,
                "options": {"tabSize": 4, "insertSpaces": True},
            },
        )

    async def organize_imports(self, file_path: Path) -> dict[str, Any]:
        """P-32: apply the ``source.organizeImports`` code action atomically."""
        await self.ensure_open(file_path)
        uri = path_to_uri(file_path)
        actions = await self._send_request(
            "textDocument/codeAction",
            {
                "textDocument": {"uri": uri},
                "range": {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": 0, "character": 0},
                },
                "context": {
                    "diagnostics": [],
                    "only": ["source.organizeImports"],
                },
            },
        )
        for action in actions or []:
            if not str(action.get("kind", "")).startswith("source.organizeImports"):
                continue
            edit = action.get("edit")
            if edit:
                return await self.apply_workspace_edit(edit)
            command = action.get("command")
            if command:
                result = await self._send_request(
                    "workspace/executeCommand",
                    {
                        "command": command.get("command", ""),
                        "arguments": command.get("arguments") or [],
                    },
                )
                edit = result.get("edit") if isinstance(result, dict) else None
                if edit:
                    return await self.apply_workspace_edit(edit)
            return {"applied": False, "reason": "no_workspace_edit"}
        return {"applied": False, "reason": "no_organize_imports_action"}

    async def prepare_call_hierarchy(
        self, file_path: Path, position: dict[str, int]
    ) -> Any:
        """P-32: ``textDocument/prepareCallHierarchy``."""
        await self.ensure_open(file_path)
        return await self._send_request(
            "textDocument/prepareCallHierarchy",
            {
                "textDocument": {"uri": path_to_uri(file_path)},
                "position": position,
            },
        )

    async def incoming_calls(self, item: dict[str, Any]) -> Any:
        """P-32: ``callHierarchy/incomingCalls`` for a prepared item."""
        return await self._send_request("callHierarchy/incomingCalls", {"item": item})

    async def outgoing_calls(self, item: dict[str, Any]) -> Any:
        """P-32: ``callHierarchy/outgoingCalls`` for a prepared item."""
        return await self._send_request("callHierarchy/outgoingCalls", {"item": item})


def _extract_diagnostics(result: Any) -> list[dict[str, Any]]:
    """Normalize a pull-diagnostics result to a list of diagnostics."""
    if isinstance(result, list):
        return result
    if not isinstance(result, dict):
        return []
    items = result.get("items")
    if isinstance(items, list):
        return items
    return []


class LSPBus:
    """LSP server manager for multiple languages."""

    def __init__(self) -> None:
        self.servers: dict[str, LSPClient] = {}
        self.server_configs: dict[str, LSPServerConfig] = {}
        self.is_running = False

        # P-32: configs come from LANGUAGE_LSP_CONFIGS; the registry owns
        # capability detection, lazy starts, idle reap and LRU eviction.
        self._initialize_server_configs()
        self.registry = LSPRegistry(self)

    def _initialize_server_configs(self) -> None:
        """Build runtime configs from ``LANGUAGE_LSP_CONFIGS`` (P-32).

        The former hard-coded six-server dict was a second source of truth:
        it diverged on commands, extensions and options. All definitions now
        live in ``app.core.lsp.config``.
        """
        self.server_configs = {
            language: LSPServerConfig.from_language_config(language, config)
            for language, config in LANGUAGE_LSP_CONFIGS.items()
        }

    async def start(self) -> None:
        """Start LSP bus (no servers: P-32 starts them lazily)."""
        if self.is_running:
            return

        self.registry.rescan()
        self.is_running = True
        logger.info("LSP bus started")

    async def stop(self) -> None:
        """Stop LSP bus and all running servers."""
        if not self.is_running:
            return

        await self.registry.stop()
        for server in self.servers.values():
            await server.stop()

        self.servers.clear()
        self.is_running = False
        logger.info("LSP bus stopped")

    async def ensure_server(self, language: str, workspace: Path) -> LSPClient:
        """Ensure LSP server is running for language (P-32 registry seam)."""
        return await self.registry.ensure_server(language, workspace)

    async def _start_server(self, language: str, workspace: Path) -> LSPClient:
        """Spawn one server — called only by :class:`LSPRegistry`."""
        if language not in self.server_configs:
            raise ValueError(f"Unsupported language: {language}")

        if language in self.servers:
            server = self.servers[language]
            if server.is_running:
                return server
            await server.stop()
            del self.servers[language]

        config = self.server_configs[language]
        server = LSPClient(config)

        try:
            await server.start(workspace)
            self.servers[language] = server
            return server
        except Exception as exc:
            logger.error("Failed to start LSP server for %s: %s", language, exc)
            await server.stop()
            raise

    async def get_server(self, language: str, workspace: Path) -> LSPClient | None:
        """Get LSP server if running."""
        if language in self.servers:
            server = self.servers[language]
            if server.is_running:
                return server
            await server.stop()
            del self.servers[language]
        return None

    async def restart_server(self, language: str, workspace: Path) -> bool:
        """Restart LSP server."""
        if language in self.servers:
            server = self.servers[language]
            success = await server.restart(workspace)
            if success:
                return True

        try:
            await self.ensure_server(language, workspace)
            return True
        except Exception as exc:
            logger.error("Failed to restart LSP server for %s: %s", language, exc)
            return False

    async def is_server_running(self, language: str) -> bool:
        """Check if server is running."""
        if language in self.servers:
            return self.servers[language].is_running
        return False

    async def notify_file_saved(self, file_path: Path) -> None:
        """Best-effort didChange+didSave across running servers."""
        target = Path(file_path)
        for server in list(self.servers.values()):
            if not server.is_running:
                continue
            try:
                await server.notify_file_saved(target)
            except Exception:  # noqa: BLE001 - never break an edit
                logger.debug("LSP didSave sync failed for %s", target)

    def get_supported_languages(self) -> list[str]:
        """Get list of supported languages."""
        return list(self.server_configs.keys())

    def get_file_extensions(self, language: str) -> list[str]:
        """Get file extensions for language."""
        if language in self.server_configs:
            return self.server_configs[language].file_extensions
        return []

    def detect_language(self, file_path: Path) -> str | None:
        """Detect language from file extension."""
        extension = Path(file_path).suffix.lower()

        for language, config in self.server_configs.items():
            if extension in config.file_extensions:
                return language

        return None


# Global LSP bus instance
_lsp_bus: LSPBus | None = None


def get_lsp_bus() -> LSPBus:
    """Get global LSP bus instance."""
    global _lsp_bus
    if _lsp_bus is None:
        _lsp_bus = LSPBus()
    return _lsp_bus


def initialize_lsp_bus(redis_client: Any = None) -> LSPBus:
    """Initialize global LSP bus.

    ``redis_client`` is accepted for backwards compatibility but ignored:
    cross-process LSP reuse was a stub and is deferred to FUTURE+ (P-31).
    """
    global _lsp_bus
    _lsp_bus = LSPBus()
    return _lsp_bus


async def notify_file_saved(file_path: str | Path) -> None:
    """Notify all running LSP servers that ``file_path`` was saved."""
    await get_lsp_bus().notify_file_saved(Path(file_path))
