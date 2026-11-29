"""Unit tests for P-04 — the ``oriahs_delete`` tool."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langchain_core.tools import ToolException

from app.core.cache import MemoryCache, set_cache
from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.oriahs_docids import get_doc_ids, remember_doc_ids
from app.tools.oriahs_delete import oriahs_delete


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config, cache and span buffer for every test."""
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    clear_span_buffer()
    set_cache(MemoryCache())
    yield
    set_cache(None)
    clear_span_buffer()
    clear_settings_cache()


def _patch_client(monkeypatch: pytest.MonkeyPatch, deleted: bool = True) -> AsyncMock:
    delete = AsyncMock(return_value=deleted)
    client = AsyncMock()
    client.delete = delete
    module = importlib.import_module("app.tools.oriahs_delete")
    monkeypatch.setattr(module, "get_oriahs_client", lambda: client)
    return delete


async def test_empty_doc_id_is_a_validation_error(monkeypatch: pytest.MonkeyPatch):
    delete = _patch_client(monkeypatch)

    with pytest.raises(ToolException, match="doc_id cannot be empty"):
        await oriahs_delete.ainvoke({"doc_id": "  "})

    delete.assert_not_awaited()


async def test_kill_switch_degrades_without_error(monkeypatch: pytest.MonkeyPatch):
    delete = _patch_client(monkeypatch)
    monkeypatch.setenv("ORYA_ORIAHS_DELETE_ENABLED", "false")
    clear_settings_cache()

    result = await oriahs_delete.ainvoke({"doc_id": "d-1"})

    assert result == "service unavailable, use grep"
    delete.assert_not_awaited()
    spans = [s for s in get_span_buffer() if s.name == "mcp.delete"]
    assert spans and spans[-1].attributes["mcp.status"] == "degraded"


async def test_success_clears_path_mapping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    delete = _patch_client(monkeypatch)
    path = tmp_path / "a.py"
    await remember_doc_ids(path, ["d-2"])

    result = await oriahs_delete.ainvoke({"doc_id": "d-2", "path": str(path)})

    assert "Deleted OriaHS document d-2" in result
    delete.assert_awaited_once_with("d-2")
    assert await get_doc_ids(path) == []
    spans = [s for s in get_span_buffer() if s.name == "mcp.delete"]
    assert spans[-1].attributes["mcp.status"] == "success"


async def test_missing_document_degrades_plainly(monkeypatch: pytest.MonkeyPatch):
    _patch_client(monkeypatch, deleted=False)

    result = await oriahs_delete.ainvoke({"doc_id": "d-3"})

    assert "not found" in result
    assert "service unavailable, use grep" in result
    spans = [s for s in get_span_buffer() if s.name == "mcp.delete"]
    assert spans[-1].attributes["mcp.status"] == "degraded"


async def test_invalid_path_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    delete = _patch_client(monkeypatch)

    with pytest.raises(ToolException, match="Invalid path"):
        await oriahs_delete.ainvoke(
            {"doc_id": "d-4", "path": str(tmp_path.parent / "outside.py")}
        )

    delete.assert_not_awaited()


async def test_transport_error_is_actionable(monkeypatch: pytest.MonkeyPatch):
    delete = AsyncMock(side_effect=RuntimeError("socket closed"))
    client = AsyncMock()
    client.delete = delete
    module = importlib.import_module("app.tools.oriahs_delete")
    monkeypatch.setattr(module, "get_oriahs_client", lambda: client)

    with pytest.raises(ToolException, match="Deletion unavailable"):
        await oriahs_delete.ainvoke({"doc_id": "d-5"})
