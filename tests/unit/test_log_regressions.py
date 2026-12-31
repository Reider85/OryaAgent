"""Regression tests for defects surfaced in the OryaAgent logs."""

from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from app.core.language.capability_layer import (
    Language,
    LanguageCapabilityLayer,
    SkillBundle,
    TaskType,
)
from app.core.retrieval.models import RetrievedChunk as ModelChunk
from app.core.ukb.router import RetrievedChunk as RouterChunk
from app.core.ukb.router import UKBRouter
from app.db.experiments import insert_event
from app.hooks.auto_format import RustfmtHook, detect_rust_edition


def test_ukb_router_uses_shared_retrieved_chunk():
    assert RouterChunk is ModelChunk
    chunk = RouterChunk(content="x", source="test")
    assert hasattr(chunk, "promote_to_dfc")
    chunk.promote_to_dfc("k")
    assert chunk.promoted_to_dfc is True


async def test_insert_event_accepts_day_and_satisfaction():
    class FakePool:
        def __init__(self) -> None:
            self.sql = ""
            self.args: tuple = ()

        async def fetchrow(self, sql: str, *args):
            self.sql = sql
            self.args = args
            return {"id": 1}

    pool = FakePool()
    await insert_event(
        session_id="s1",
        experiment_id="exp",
        variant="a",
        sticky_key_hash="h",
        day="2026-12-31",
        success=True,
        cost_usd=0.5,
        steps=2,
        satisfaction=1,
        pool=pool,
    )
    assert "satisfaction" in pool.sql
    assert "day" in pool.sql
    assert pool.args[4] == date(2026, 12, 31)
    assert pool.args[8] == 1


def test_detect_rust_edition_from_crate_and_workspace(tmp_path: Path):
    crate = tmp_path / "crate"
    src = crate / "src"
    src.mkdir(parents=True)
    source = src / "lib.rs"
    source.write_text("pub fn x() {}\n", encoding="utf-8")

    (crate / "Cargo.toml").write_text(
        '[package]\nname = "x"\nedition = "2024"\n', encoding="utf-8"
    )
    assert detect_rust_edition(source) == "2024"
    assert RustfmtHook().build_command(source) == [
        "rustfmt",
        "--edition",
        "2024",
        str(source),
    ]

    (crate / "Cargo.toml").write_text(
        '[package]\nname = "x"\nedition.workspace = true\n', encoding="utf-8"
    )
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["crate"]\n[workspace.package]\nedition = "2024"\n',
        encoding="utf-8",
    )
    assert detect_rust_edition(source) == "2024"


async def test_auto_format_runs_sync_subprocess_off_loop(monkeypatch, tmp_path: Path):
    source = tmp_path / "a.rs"
    source.write_text("fn main() {}\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr("app.hooks.auto_format.subprocess.run", fake_run)
    await RustfmtHook()._format_file(source)
    assert calls and calls[0][0] == "rustfmt"
    assert "--edition" in calls[0]


async def test_auto_format_failure_reports_stderr(monkeypatch, tmp_path: Path):
    source = tmp_path / "a.rs"
    source.write_text("fn main() {}\n", encoding="utf-8")

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="error: parse failed"
        )

    monkeypatch.setattr("app.hooks.auto_format.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="parse failed"):
        await RustfmtHook()._format_file(source)


async def test_capability_layer_uses_current_orchestrator_api():
    class FakeOrchestrator:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def orchestrate(self, session_state, top_k=5, *, query=None):
            self.calls.append(
                {"session_state": session_state, "top_k": top_k, "query": query}
            )
            return [ModelChunk(content="ctx", source="test")]

    layer = object.__new__(LanguageCapabilityLayer)
    layer.retrieval_orchestrator = FakeOrchestrator()
    bundle = SkillBundle(
        id="python.code_generation",
        name="Python Code Generation",
        language=Language.PYTHON,
        task_type=TaskType.CODE_GENERATION,
        skills=["code_generation"],
        capabilities=["memory.semantic"],
    )
    result = await layer._execute_skill_bundle(
        bundle, {"task": "write a function", "language": "python"}
    )
    assert result["success"] is True
    assert result["retrieved_count"] == 1
    assert layer.retrieval_orchestrator.calls[0]["query"] == "write a function"


async def test_lsp_namespace_handles_server_response(monkeypatch):
    class FakeLSPServer:
        initialized = True

        async def call_tool(self, tool_name: str, arguments: dict):
            assert tool_name == "lsp.symbol_search"
            assert arguments["query"] == "foo"
            return {
                "result": {
                    "success": True,
                    "symbols": [
                        {
                            "name": "foo",
                            "kind": "function",
                            "location": {"file": "a.py", "line": 3},
                        }
                    ],
                },
                "metadata": {"success": True},
            }

    monkeypatch.setattr("app.mcp.lsp_mcp.get_lsp_mcp_server", lambda: FakeLSPServer())
    chunks = await UKBRouter()._lsp_namespace("foo", None)
    assert len(chunks) == 1
    assert chunks[0].content == "foo"
    assert chunks[0].metadata["file"] == "a.py"


async def test_lsp_namespace_missing_positional_args_degrades(monkeypatch):
    class FakeLSPServer:
        initialized = True

        async def call_tool(self, tool_name: str, arguments: dict):
            raise AssertionError("positional tool must not be called without coords")

    monkeypatch.setattr("app.mcp.lsp_mcp.get_lsp_mcp_server", lambda: FakeLSPServer())
    chunks = await UKBRouter()._lsp_namespace("foo", "lsp.def")
    assert len(chunks) == 1
    assert chunks[0].metadata["reason"] == "missing_arguments"


def test_lsp_mcp_server_getter():
    from app.mcp.lsp_mcp import LSPMCPServer, get_lsp_mcp_server

    first = get_lsp_mcp_server()
    second = get_lsp_mcp_server()
    assert isinstance(first, LSPMCPServer)
    assert first is second


def test_lsp_result_normalizer_legacy_envelope():
    payload = [
        json.dumps({"content": "LSP result", "score": 0.8}),
    ]
    items = UKBRouter._lsp_result_items({"content": [{"text": payload[0]}]})
    assert items == [{"content": "LSP result", "score": 0.8}]
