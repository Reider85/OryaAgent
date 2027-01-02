"""LSP server registry: capability detection and lazy lifecycle (P-32).

The registry decides whether a language is usable in the current environment
(binary in ``PATH``, explicit disable list), starts servers on first request,
reaps idle ones and evicts the least recently used server above
``lsp_max_servers``. Failures degrade — the agent loop never sees a transport
exception from this layer.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from typing import TYPE_CHECKING, Any

from app.core.config import get_settings
from app.core.lsp.metrics import (
    record_language_disabled,
    record_server_start,
    record_server_stop,
)
from app.core.observability.spans import emit_span

if TYPE_CHECKING:
    from app.core.lsp.bus import LSPBus, LSPClient

logger = logging.getLogger(__name__)


class LanguageDisabledError(RuntimeError):
    """Tool-seam signal that a language has no usable LSP server."""


class LSPRegistry:
    """Capability detection + bounded, lazy LSP server lifecycle."""

    def __init__(self, bus: LSPBus) -> None:
        self._bus = bus
        self._last_used: dict[str, float] = {}
        self._enabled: dict[str, bool] = {}
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.rescan()

    # -- capability detection ------------------------------------------

    def rescan(self) -> None:
        """Re-detect server binaries after a settings/environment change."""
        settings = get_settings()
        explicit = {
            item.strip()
            for item in settings.lsp_disabled_languages.split(",")
            if item.strip()
        }
        for language, config in self._bus.server_configs.items():
            binary = config.command[0] if config.command else ""
            found = (
                bool(shutil.which(binary))
                if settings.lsp_server_check_enabled
                else True
            )
            enabled = found and language not in explicit
            self._enabled[language] = enabled
            record_language_disabled(language, disabled=not enabled)
            if not enabled:
                emit_span(
                    span_type="lsp.language_disabled",
                    name=f"lsp.language_disabled:{language}",
                    attributes={
                        "lsp.language": language,
                        "lsp.server": config.server_name,
                        "lsp.binary": binary,
                        "lsp.degraded": True,
                    },
                )

    def is_enabled(self, language: str) -> bool:
        """Whether this language has a usable LSP server in this environment."""
        return self._enabled.get(language, False)

    def get_available_languages(self) -> list[str]:
        """Enabled language keys for the system-prompt capability note."""
        return [
            name
            for name in self._bus.get_supported_languages()
            if self.is_enabled(name)
        ]

    # -- lifecycle ------------------------------------------------------

    async def ensure_server(self, language: str, workspace: Any) -> LSPClient:
        """Start ``language`` on first use, reaping and evicting as needed."""
        if language not in self._bus.server_configs:
            raise ValueError(f"Unsupported language: {language}")
        if not self.is_enabled(language):
            raise LanguageDisabledError(language)

        await self.reap_idle()
        server = self._bus.servers.get(language)
        if server is not None and server.is_running:
            self._touch(language)
            return server

        if language not in self._bus.servers:
            limit = get_settings().lsp_max_servers
            if len(self._bus.servers) >= limit and self._bus.servers:
                victim = min(
                    self._bus.servers,
                    key=lambda key: self._last_used.get(key, 0.0),
                )
                if victim != language:
                    await self._stop_server(victim)

        server = await self._bus._start_server(language, workspace)
        self._bus.servers[language] = server
        self._touch(language)
        record_server_start(language)
        self._ensure_reaper()
        return server

    async def reap_idle(self) -> None:
        """Stop servers untouched for ``lsp_idle_timeout_s`` seconds."""
        timeout = get_settings().lsp_idle_timeout_s
        if timeout <= 0:
            return
        now = time.monotonic()
        for language in list(self._bus.servers):
            last = self._last_used.get(language, now)
            if now - last >= timeout:
                await self._stop_server(language)

    async def stop(self) -> None:
        """Cancel the reaper and forget all lifecycle bookkeeping."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - best effort during shutdown
                pass
        self._loop = None
        self._last_used.clear()
        for language in list(self._bus.servers):
            record_server_stop(language)

    # -- internals ------------------------------------------------------

    def _touch(self, language: str) -> None:
        self._last_used[language] = time.monotonic()

    async def _stop_server(self, language: str) -> None:
        server = self._bus.servers.pop(language, None)
        self._last_used.pop(language, None)
        record_server_stop(language)
        if server is not None:
            try:
                await server.stop()
            except Exception as exc:  # noqa: BLE001 - never break a turn
                logger.debug("idle LSP shutdown failed for %s: %s", language, exc)

    def _ensure_reaper(self) -> None:
        if get_settings().lsp_idle_timeout_s <= 0:
            return
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            task, self._task = self._task, None
            if task is not None and not task.done():
                task.cancel()
            self._loop = loop
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._reaper_loop(), name="lsp-idle-reaper"
            )

    async def _reaper_loop(self) -> None:
        interval = min(max(get_settings().lsp_idle_timeout_s / 2, 1.0), 60.0)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.reap_idle()
            except Exception as exc:  # noqa: BLE001 - background task survives
                logger.debug("LSP idle reaper failed: %s", exc)
