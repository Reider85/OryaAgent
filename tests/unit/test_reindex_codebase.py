"""Unit tests for P-05 — git-aware ``reindex_codebase``."""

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
from app.core.reindex_state import ReindexState
from app.tools.reindex_codebase import reindex_codebase

module = importlib.import_module("app.tools.reindex_codebase")


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    set_cache(MemoryCache())
    clear_settings_cache()
    clear_span_buffer()
    yield
    clear_span_buffer()
    clear_settings_cache()
    set_cache(None)


def _stub_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    files: list[Path],
    deleted: list[Path] | None = None,
    head: str = "abc123",
) -> AsyncMock:
    monkeypatch.setattr(
        module,
        "_collect_files",
        lambda root, depth, full: (files, deleted or [], head),
    )
    index = AsyncMock(return_value=[{"status": "success"}])
    monkeypatch.setattr(module, "_index_file", index)
    client = AsyncMock()
    client.health_check = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "get_mcp_client", lambda: client)
    return index


def _watch_progress(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    frames: list[dict] = []

    def dispatch(name: str, data: dict) -> None:
        assert name == "tool_progress"
        frames.append(data)

    monkeypatch.setattr(module, "dispatch_custom_event", dispatch)
    return frames


def _spans() -> list:
    return [s for s in get_span_buffer() if s.name == "mcp.reindex_codebase"]


async def test_empty_path_is_a_validation_error(monkeypatch: pytest.MonkeyPatch):
    _stub_run(monkeypatch, files=[])

    with pytest.raises(ToolException, match="Path cannot be empty"):
        await reindex_codebase.ainvoke({"path": "  "})


async def test_invalid_history_depth_is_a_validation_error(
    monkeypatch: pytest.MonkeyPatch,
):
    _stub_run(monkeypatch, files=[])

    with pytest.raises(ToolException, match="history_depth must be at least 1"):
        await reindex_codebase.ainvoke({"history_depth": 0})


async def test_kill_switch_degrades_without_indexing(monkeypatch: pytest.MonkeyPatch):
    index = _stub_run(monkeypatch, files=[Path("a.py")])
    monkeypatch.setenv("ORYA_REINDEX_CODEBASE_ENABLED", "false")
    clear_settings_cache()

    result = await reindex_codebase.ainvoke({})

    assert result == "service unavailable, use grep"
    index.assert_not_awaited()
    spans = _spans()
    assert spans and spans[-1].attributes["mcp.status"] == "degraded"
    assert spans[-1].attributes["source"] == "kill_switch"


async def test_batches_files_and_streams_progress(monkeypatch: pytest.MonkeyPatch):
    files = [Path(f"file_{i}.py") for i in range(12)]
    index = _stub_run(monkeypatch, files=files)
    frames = _watch_progress(monkeypatch)
    save = AsyncMock()
    clear = AsyncMock()
    monkeypatch.setattr(module, "save_state", save)
    monkeypatch.setattr(module, "clear_state", clear)

    result = await reindex_codebase.ainvoke({"path": "."})

    assert index.await_count == 12
    assert [f["message"] for f in frames] == [
        "Found 12 files to index",
        "Indexed 10/12 files",
        "Indexed 12/12 files",
        "Done. Indexed 12/12 files",
    ]
    assert [f["progress"] for f in frames] == [
        0.0,
        10 / 12,
        1.0,
        1.0,
    ]
    assert all(f["partial"] for f in frames[:-1])
    assert frames[-1]["partial"] is False
    assert all(frame["tool"] == "reindex_codebase" for frame in frames)
    assert save.await_count == 2
    clear.assert_awaited_once()
    assert "12/12 files indexed" in result
    assert _spans()[-1].attributes["reindex_files"] == 12


async def test_resume_skips_checkpointed_files(monkeypatch: pytest.MonkeyPatch):
    files = [Path("a.py"), Path("b.py")]
    index = _stub_run(monkeypatch, files=files)
    frames = _watch_progress(monkeypatch)
    state = ReindexState(head="abc123", done=[str(files[0])], next_index=1)
    monkeypatch.setattr(module, "load_state", AsyncMock(return_value=state))
    monkeypatch.setattr(module, "save_state", AsyncMock())
    monkeypatch.setattr(module, "clear_state", AsyncMock())

    result = await reindex_codebase.ainvoke({"path": "."})

    assert index.await_count == 1
    assert "resuming" in frames[0]["message"]
    assert "1 resumed" in result
    assert _spans()[-1].attributes["reindex_resumed"] == 1


async def test_deleted_files_are_cleaned_via_docid_cache(
    monkeypatch: pytest.MonkeyPatch,
):
    _stub_run(monkeypatch, files=[], deleted=[Path("gone.py")])
    delete = AsyncMock(return_value=True)
    client = AsyncMock()
    client.delete = delete
    monkeypatch.setattr(module, "get_oriahs_client", lambda: client)
    monkeypatch.setattr(module, "get_doc_ids", AsyncMock(return_value=["doc-1"]))
    forget = AsyncMock()
    monkeypatch.setattr(module, "forget_doc_ids", forget)

    result = await reindex_codebase.ainvoke({"path": "."})

    delete.assert_awaited_once_with("doc-1")
    forget.assert_awaited_once()
    assert "1 stale docs removed" in result
    assert _spans()[-1].attributes["reindex_deleted"] == 1


async def test_unhealthy_mcp_is_actionable(monkeypatch: pytest.MonkeyPatch):
    _stub_run(monkeypatch, files=[Path("a.py")])
    module_obj = importlib.import_module("app.tools.reindex_codebase")
    client = AsyncMock()
    client.health_check = AsyncMock(return_value=False)
    monkeypatch.setattr(module_obj, "get_mcp_client", lambda: client)

    with pytest.raises(ToolException, match="not available"):
        await reindex_codebase.ainvoke({"path": "."})


def test_collect_files_uses_git_diff_and_working_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    outputs: dict[str, str] = {
        "rev-parse": "deadbeef\n",
        "rev-list": "3\n",
        "diff --name-only HEAD~1 HEAD --diff-filter=ACMRT": "a.py\nskip.bin\n",
        "diff --name-only HEAD~1 HEAD --diff-filter=D": "gone.py\n",
        "diff --name-only --diff-filter=ACMRT": "b.py\n",
        "diff --name-only --diff-filter=D": "",
        "ls-files --others --exclude-standard": "new.md\n",
    }
    commands: list[list[str]] = []

    def fake_git(args: list[str], cwd: Path) -> str | None:
        commands.append(args)
        key = " ".join(args)
        if key.startswith("git"):
            key = key.removeprefix("git ")
        for prefix, value in outputs.items():
            if key.startswith(prefix):
                return value
        return ""

    monkeypatch.setattr(module, "_git", fake_git)
    for name in ("a.py", "b.py", "new.md", "skip.bin"):
        (tmp_path / name).write_text("x", encoding="utf-8")

    files, deleted, head = module._collect_files(tmp_path, 1, False)

    assert [path.name for path in files] == ["a.py", "b.py", "new.md"]
    assert [path.name for path in deleted] == ["gone.py"]
    assert head == "deadbeef"
    assert any("HEAD~1" in " ".join(cmd) for cmd in commands)
