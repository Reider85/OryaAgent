"""Push-diagnostics cache for LSP servers (P-31).

Many language servers (notably ``rust-analyzer``) do not implement the
pull diagnostic request (``textDocument/diagnostic``); they publish
``textDocument/publishDiagnostics`` notifications instead. This store
keeps the latest diagnostics per document URI and exposes an event so a
tool can wait for the first publication after ``didOpen``.
"""

from __future__ import annotations

import asyncio
from typing import Any


class DiagnosticsStore:
    """Latest ``publishDiagnostics`` payload per document URI."""

    def __init__(self) -> None:
        self._by_uri: dict[str, list[dict[str, Any]]] = {}
        self._events: dict[str, asyncio.Event] = {}

    def publish(self, params: dict[str, Any]) -> None:
        """Handle a ``textDocument/publishDiagnostics`` notification."""
        uri = params.get("uri")
        if not uri:
            return
        self._by_uri[uri] = list(params.get("diagnostics") or [])
        event = self._events.get(uri)
        if event is None:
            event = asyncio.Event()
            self._events[uri] = event
        event.set()

    def get(self, uri: str) -> list[dict[str, Any]]:
        """Return the cached diagnostics for ``uri`` (possibly empty)."""
        return list(self._by_uri.get(uri, []))

    def has(self, uri: str) -> bool:
        return uri in self._by_uri

    def clear(self, uri: str) -> None:
        self._by_uri.pop(uri, None)
        event = self._events.get(uri)
        if event is not None:
            event.clear()

    async def wait(self, uri: str, timeout: float = 10.0) -> list[dict[str, Any]]:
        """Wait for a publication for ``uri``; return the cached list.

        ``timeout <= 0`` waits indefinitely. On timeout the currently
        cached value is returned (which may be an empty list).
        """
        if uri in self._by_uri:
            return self.get(uri)
        event = self._events.get(uri)
        if event is None:
            event = asyncio.Event()
            self._events[uri] = event
        if timeout and timeout > 0:
            try:
                await asyncio.wait_for(event.wait(), timeout=timeout)
            except TimeoutError:
                return self.get(uri)
        else:
            await event.wait()
        return self.get(uri)
