"""Unit tests for P-32 — LSP registry lifecycle and capability detection."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import clear_settings_cache
from app.core.lsp.bus import LSPBus
from app.core.lsp.metrics import get_lsp_stats, reset_lsp_stats
from app.core.lsp.registry import LanguageDisabledError, LSPRegistry
from app.core.observability.spans import clear_span_buffer, get_span_buffer


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {
            "LSP_MAX_SERVERS",
            "LSP_IDLE_TIMEOUT_S",
            "LSP_SERVER_CHECK_ENABLED",
            "LSP_DISABLED_LANGUAGES",
        }:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_lsp_stats()
    clear_span_buffer()
    yield
    clear_settings_cache()
    reset_lsp_stats()
    clear_span_buffer()


def _bus() -> LSPBus:
    return LSPBus()


def test_rescan_degrades_languages_without_binary(monkeypatch):
    monkeypatch.setattr("app.core.lsp.registry.shutil.which", lambda _cmd: None)
    bus = _bus()
    registry = LSPRegistry(bus)

    assert registry.get_available_languages() == []
    assert get_lsp_stats()["disabled"]["python"] is True
    assert any(span.span_type == "lsp.language_disabled" for span in get_span_buffer())


def test_rescan_can_be_disabled_and_respects_explicit_list(monkeypatch):
    monkeypatch.setenv("LSP_SERVER_CHECK_ENABLED", "false")
    monkeypatch.setenv("LSP_DISABLED_LANGUAGES", "cpp, swift")
    clear_settings_cache()
    registry = LSPRegistry(_bus())

    assert registry.is_enabled("python") is True
    assert registry.is_enabled("cpp") is False
    assert registry.is_enabled("swift") is False


async def test_ensure_server_is_lazy_and_cached(monkeypatch):
    monkeypatch.setenv("LSP_SERVER_CHECK_ENABLED", "false")
    monkeypatch.setenv("LSP_IDLE_TIMEOUT_S", "0")
    clear_settings_cache()
    bus = _bus()
    fake = SimpleNamespace(is_running=True, stop=AsyncMock())
    monkeypatch.setattr(bus, "_start_server", AsyncMock(return_value=fake))

    first = await bus.ensure_server("python", Path.cwd())
    second = await bus.ensure_server("python", Path.cwd())

    assert first is fake and second is fake
    assert bus._start_server.await_count == 1


async def test_lru_eviction_stops_least_recently_used(monkeypatch):
    monkeypatch.setenv("LSP_SERVER_CHECK_ENABLED", "false")
    monkeypatch.setenv("LSP_IDLE_TIMEOUT_S", "0")
    monkeypatch.setenv("LSP_MAX_SERVERS", "2")
    clear_settings_cache()
    bus = _bus()

    servers: dict[str, object] = {}

    async def start(language: str, _workspace: Path):
        server = SimpleNamespace(is_running=True, stop=AsyncMock())
        servers[language] = server
        bus.servers[language] = server  # type: ignore[assignment]
        return server

    monkeypatch.setattr(bus, "_start_server", start)
    await bus.ensure_server("python", Path.cwd())
    await asyncio.sleep(0.01)
    await bus.ensure_server("rust", Path.cwd())
    third = await bus.ensure_server("go", Path.cwd())

    assert third is servers["go"]
    assert "python" not in bus.servers
    assert set(bus.servers) == {"rust", "go"}
    servers["python"].stop.assert_awaited_once()  # type: ignore[attr-defined]


async def test_idle_reap_stops_untouched_servers(monkeypatch):
    monkeypatch.setenv("LSP_IDLE_TIMEOUT_S", "0.01")
    clear_settings_cache()
    bus = _bus()
    fake = SimpleNamespace(is_running=True, stop=AsyncMock())
    bus.servers["python"] = fake  # type: ignore[assignment]
    registry = bus.registry
    registry._last_used["python"] = time.monotonic() - 1

    await registry.reap_idle()

    assert "python" not in bus.servers
    fake.stop.assert_awaited_once()


async def test_disabled_language_does_not_evict_warm_server(monkeypatch):
    monkeypatch.setenv("LSP_IDLE_TIMEOUT_S", "0")
    monkeypatch.setenv("LSP_MAX_SERVERS", "1")
    monkeypatch.setenv("LSP_DISABLED_LANGUAGES", "rust")
    monkeypatch.setenv("LSP_SERVER_CHECK_ENABLED", "false")
    clear_settings_cache()
    bus = _bus()
    warm = SimpleNamespace(is_running=True, stop=AsyncMock())
    bus.servers["python"] = warm  # type: ignore[assignment]
    start = AsyncMock()
    monkeypatch.setattr(bus, "_start_server", start)

    with pytest.raises(LanguageDisabledError):
        await bus.ensure_server("rust", Path.cwd())

    assert bus.servers["python"] is warm
    warm.stop.assert_not_awaited()
    start.assert_not_awaited()
