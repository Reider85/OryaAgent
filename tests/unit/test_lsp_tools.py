"""Unit tests for P-32 — format/organize-imports/call-hierarchy tools."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import clear_settings_cache
from app.core.lsp.metrics import get_lsp_stats, reset_lsp_stats
from app.core.observability.spans import clear_span_buffer
from app.tools.lsp import (
    lsp_call_hierarchy,
    lsp_format,
    lsp_organize_imports,
)


class FakeServer:
    def __init__(self, *, supports: bool = True) -> None:
        self.supports_all = supports
        self.calls: list[str] = []

    def supports(self, _method: str) -> bool:
        return self.supports_all

    async def ensure_open(self, _path: Path) -> None:
        return None

    async def formatting(self, _path: Path):
        self.calls.append("formatting")
        return [{"newText": "formatted"}]

    async def apply_workspace_edit(self, _edit: dict):
        self.calls.append("applyEdit")
        return {"applied": True}

    async def organize_imports(self, _path: Path) -> dict:
        self.calls.append("organizeImports")
        return {"applied": True}

    async def prepare_call_hierarchy(self, _path: Path, _position: dict):
        self.calls.append("prepareCallHierarchy")
        return [{"name": "main"}]

    async def incoming_calls(self, _item: dict):
        self.calls.append("incomingCalls")
        return [{"from": "caller"}]

    async def outgoing_calls(self, _item: dict):
        self.calls.append("outgoingCalls")
        return [{"to": "callee"}]


class FakeBus:
    def __init__(self, server: FakeServer, *, enabled: bool = True) -> None:
        self.server = server
        self.registry = SimpleNamespace(is_enabled=lambda _language: enabled)

    def detect_language(self, path: Path) -> str | None:
        return "python" if path.suffix == ".py" else None

    async def ensure_server(self, _language: str, _workspace: Path):
        return self.server


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_lsp_stats()
    clear_span_buffer()
    (tmp_path / "main.py").write_text("x=1\n", encoding="utf-8")
    yield
    clear_settings_cache()
    reset_lsp_stats()
    clear_span_buffer()


def _install_fake_bus(monkeypatch, bus: FakeBus) -> None:
    import app.tools.lsp as lsp_module

    monkeypatch.setattr(lsp_module, "get_lsp_bus", lambda: bus)


async def test_format_applies_edits_and_records_metrics(monkeypatch):
    server = FakeServer()
    _install_fake_bus(monkeypatch, FakeBus(server))

    result = await lsp_format.ainvoke({"file_path": "main.py"})

    assert result["success"] is True
    assert result["applied"] is True
    assert result["edit_count"] == 1
    assert server.calls == ["formatting", "applyEdit"]
    assert get_lsp_stats()["calls"][("lsp_format", "python", "ok")] == 1


async def test_format_degrades_without_raising_when_language_disabled(monkeypatch):
    _install_fake_bus(monkeypatch, FakeBus(FakeServer(), enabled=False))

    result = await lsp_format.ainvoke({"file_path": "main.py"})

    assert result["degraded"] is True
    assert result["fallback"] == "read+grep"
    assert get_lsp_stats()["calls"][("lsp_format", "python", "degraded")] == 1


async def test_format_degrades_when_server_lacks_capability(monkeypatch):
    _install_fake_bus(monkeypatch, FakeBus(FakeServer(supports=False)))

    result = await lsp_format.ainvoke({"file_path": "main.py"})

    assert result["degraded"] is True
    assert result["lsp.format.fallback"] is True


async def test_organize_imports_applies_workspace_edit(monkeypatch):
    server = FakeServer()
    _install_fake_bus(monkeypatch, FakeBus(server))

    result = await lsp_organize_imports.ainvoke({"file_path": "main.py"})

    assert result["applied"] is True
    assert server.calls == ["organizeImports"]
    assert get_lsp_stats()["calls"][("lsp_organize_imports", "python", "ok")] == 1


async def test_call_hierarchy_returns_both_directions(monkeypatch):
    server = FakeServer()
    _install_fake_bus(monkeypatch, FakeBus(server))

    result = await lsp_call_hierarchy.ainvoke(
        {"file_path": "main.py", "line": 0, "column": 0}
    )

    assert result["incoming_calls"] == [{"from": "caller"}]
    assert result["outgoing_calls"] == [{"to": "callee"}]
    assert "prepareCallHierarchy" in server.calls


async def test_call_hierarchy_degrades_on_missing_capability(monkeypatch):
    _install_fake_bus(monkeypatch, FakeBus(FakeServer(supports=False)))

    result = await lsp_call_hierarchy.ainvoke(
        {"file_path": "main.py", "line": 0, "column": 0}
    )

    assert result["reason"] == "call_hierarchy_unsupported"
