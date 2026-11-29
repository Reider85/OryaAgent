"""Unit tests for P-04 — the ``oriahs_wait_index`` tool."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langchain_core.tools import ToolException

from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.tools.oriahs_wait_index import oriahs_wait_index


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config and span buffer for every test."""
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_ORIAHS_WAIT_POLL_INTERVAL_S", "0.05")
    monkeypatch.setenv("ORYA_ORIAHS_WAIT_TIMEOUT_S", "0.05")
    clear_settings_cache()
    clear_span_buffer()
    yield
    clear_span_buffer()
    clear_settings_cache()


def _spy(monkeypatch: pytest.MonkeyPatch, responses: list[dict]) -> AsyncMock:
    """Patch the injected client plus asyncio sleep (no real waiting)."""
    wait = AsyncMock(side_effect=responses)
    client = AsyncMock()
    client.wait_index = wait
    module = importlib.import_module("app.tools.oriahs_wait_index")
    monkeypatch.setattr(module, "get_oriahs_client", lambda: client)

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(module.asyncio, "sleep", no_sleep)
    return wait


async def test_empty_token_is_a_validation_error(monkeypatch: pytest.MonkeyPatch):
    _spy(monkeypatch, [{"status": "done"}])

    with pytest.raises(ToolException, match="Token cannot be empty"):
        await oriahs_wait_index.ainvoke({"token": "  "})


async def test_kill_switch_degrades_without_error(monkeypatch: pytest.MonkeyPatch):
    wait = _spy(monkeypatch, [{"status": "done"}])
    monkeypatch.setenv("ORYA_ORIAHS_WAIT_INDEX_ENABLED", "false")
    clear_settings_cache()

    result = await oriahs_wait_index.ainvoke({"token": "tok-1"})

    assert result == "service unavailable, use grep"
    wait.assert_not_awaited()
    spans = [s for s in get_span_buffer() if s.name == "mcp.wait_index"]
    assert spans and spans[-1].attributes["mcp.status"] == "degraded"
    assert spans[-1].attributes["source"] == "kill_switch"


async def test_polls_until_done(monkeypatch: pytest.MonkeyPatch):
    wait = _spy(monkeypatch, [{"status": "pending"}, {"status": "done"}])

    result = await oriahs_wait_index.ainvoke({"token": "tok-2"})

    assert "done" in result
    assert wait.await_count == 2
    spans = [s for s in get_span_buffer() if s.name == "mcp.wait_index"]
    assert spans[-1].attributes["wait_status"] == "done"
    assert spans[-1].attributes["wait_polls"] == 2


async def test_dead_job_degrades_plainly(monkeypatch: pytest.MonkeyPatch):
    _spy(monkeypatch, [{"status": "dead", "message": "index failed"}])

    result = await oriahs_wait_index.ainvoke({"token": "tok-3"})

    assert "dead" in result
    assert "service unavailable, use grep" in result
    spans = [s for s in get_span_buffer() if s.name == "mcp.wait_index"]
    assert spans[-1].attributes["mcp.status"] == "degraded"


async def test_timeout_degrades_plainly(monkeypatch: pytest.MonkeyPatch):
    wait = _spy(monkeypatch, [{"status": "pending"}])
    module = importlib.import_module("app.tools.oriahs_wait_index")
    ticks = iter(range(100))
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))

    result = await oriahs_wait_index.ainvoke({"token": "tok-4"})

    assert "still in progress" in result
    assert "service unavailable, use grep" in result
    assert wait.await_count == 1
    spans = [s for s in get_span_buffer() if s.name == "mcp.wait_index"]
    assert spans[-1].attributes["mcp.status"] == "timeout"


async def test_transport_error_is_actionable(monkeypatch: pytest.MonkeyPatch):
    wait = AsyncMock(side_effect=RuntimeError("socket closed"))
    client = AsyncMock()
    client.wait_index = wait
    module = importlib.import_module("app.tools.oriahs_wait_index")
    monkeypatch.setattr(module, "get_oriahs_client", lambda: client)

    with pytest.raises(ToolException, match="Wait-for-index unavailable"):
        await oriahs_wait_index.ainvoke({"token": "tok-5"})
