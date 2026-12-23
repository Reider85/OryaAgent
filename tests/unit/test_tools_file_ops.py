"""Unit tests for P-35 file-operation tools and their permission gate."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
from pathlib import Path

import pytest
from langchain_core.tools import ToolException

from app.core.agents_md.context import (
    approve_protected_file,
    clear_protected_approvals,
)
from app.core.cache import MemoryCache, get_cache, set_cache
from app.core.config import clear_settings_cache
from app.core.permissions import PermissionConfig, PermissionPolicy
from app.core.prompt import _BEHAVIOR_RULES_BLOCK
from app.core.security import UNTRUSTED_CONTENT_END, UNTRUSTED_CONTENT_START
from app.core.tools import get_tools
from app.tools import chmod as chmod_tool
from app.tools import copy as copy_tool
from app.tools import delete as delete_tool
from app.tools import find as find_tool
from app.tools import list as list_tool
from app.tools import mkdir as mkdir_tool
from app.tools import move as move_tool
from tests.integration.test_tools_integration import EXPECTED_NAMES


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    cache = MemoryCache()
    set_cache(cache)
    clear_protected_approvals()
    yield cache
    clear_protected_approvals()
    set_cache(None)
    clear_settings_cache()


def _payload(result: str) -> dict:
    content = result.strip()
    assert content.startswith(UNTRUSTED_CONTENT_START)
    assert content.endswith(UNTRUSTED_CONTENT_END)
    inner = content[len(UNTRUSTED_CONTENT_START) : -len(UNTRUSTED_CONTENT_END)]
    return json.loads(inner.strip())


def test_registry_order_after_glob():
    names = [tool.name for tool in get_tools()]
    assert names == EXPECTED_NAMES
    assert names[6:13] == [
        "list",
        "find",
        "delete",
        "mkdir",
        "move",
        "copy",
        "chmod",
    ]


def _load_legacy_registry():
    """Load ``app/core/tools.py`` explicitly (normal import resolves to the package)."""
    path = Path(__file__).resolve().parents[2] / "app" / "core" / "tools.py"
    spec = importlib.util.spec_from_file_location("_orya_legacy_tools", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("session_id", [None, "session-1"])
def test_legacy_registry_mirrors_live_package(session_id: str | None):
    """P-35/P-36: both ``get_tools()`` definitions stay in sync, even with session_id."""
    from langchain_core.tools import StructuredTool

    from app.mcp.bridge import reset_mcp_tools, set_mcp_tools

    legacy = _load_legacy_registry()

    async def _read_file(**_: object) -> str:
        return "ok"

    external = StructuredTool.from_function(
        coroutine=_read_file,
        name="mcp__stub__read_file",
        description="[MCP:stub] Read a file",
        args_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        infer_schema=False,
    )
    set_mcp_tools([external])
    try:
        assert [tool.name for tool in legacy.get_tools(session_id)] == [
            tool.name for tool in get_tools(session_id)
        ]
    finally:
        reset_mcp_tools()

    assert [tool.name for tool in legacy.get_tools(session_id)] == EXPECTED_NAMES


async def test_list_reads_entries_with_depth_and_uses_cache(tmp_path: Path):
    (tmp_path / "a.py").write_text("a")
    nested = tmp_path / "pkg"
    nested.mkdir()
    (nested / "b.py").write_text("b")

    result = _payload(await list_tool.ainvoke({"dir_path": str(tmp_path)}))
    assert result["count"] == 2
    assert {entry["name"] for entry in result["entries"]} == {"a.py", "pkg"}
    assert next(e for e in result["entries"] if e["name"] == "pkg")["type"] == "dir"

    deep = _payload(await list_tool.ainvoke({"dir_path": str(tmp_path), "depth": 2}))
    assert "pkg/b.py" in {entry["name"] for entry in deep["entries"]}

    cache = get_cache()
    before = cache.hits
    await list_tool.ainvoke({"dir_path": str(tmp_path)})
    assert cache.hits == before + 1

    with pytest.raises(ToolException, match="depth"):
        await list_tool.ainvoke({"dir_path": str(tmp_path), "depth": 4})


async def test_find_filters_names_via_rg_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "a.py").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    nested = tmp_path / "pkg"
    nested.mkdir()

    async def fake_rg(argv, timeout, max_events, mode):
        return [str(tmp_path / "a.py"), str(tmp_path / "b.txt")], False, 0, ""

    find_module = importlib.import_module("app.tools.find")
    monkeypatch.setattr(find_module, "_run_rg", fake_rg)

    files = _payload(
        await find_tool.ainvoke({"pattern": "*.py", "root": str(tmp_path)})
    )
    assert files["files"] == ["a.py"]

    dirs = _payload(
        await find_tool.ainvoke(
            {"pattern": "pkg", "root": str(tmp_path), "type": "dir"}
        )
    )
    assert dirs["files"] == ["pkg"]

    with pytest.raises(ToolException, match="type"):
        await find_tool.ainvoke({"pattern": "*", "type": "bogus"})


async def test_delete_removes_file_and_refuses_roots_and_protected(
    tmp_path: Path,
):
    target = tmp_path / "gone.txt"
    target.write_text("x")
    result = _payload(await delete_tool.ainvoke({"path": str(target)}))
    assert result["deleted"] is True
    assert not target.exists()

    with pytest.raises(ToolException, match="allowed root"):
        await delete_tool.ainvoke({"path": str(tmp_path)})

    protected = tmp_path / "AGENTS.md"
    protected.write_text("instructions")
    refused = _payload(await delete_tool.ainvoke({"path": str(protected)}))
    assert refused["status"] == "refused"

    directory = tmp_path / "dir"
    directory.mkdir()
    with pytest.raises(ToolException, match="recursive"):
        await delete_tool.ainvoke({"path": str(directory)})


async def test_mkdir_move_copy_and_overwrite_rules(tmp_path: Path):
    created = _payload(await mkdir_tool.ainvoke({"path": str(tmp_path / "x" / "y")}))
    assert created["created"] is True
    again = _payload(await mkdir_tool.ainvoke({"path": str(tmp_path / "x" / "y")}))
    assert again["created"] is False

    source = tmp_path / "src.txt"
    source.write_text("payload")
    destination = tmp_path / "dst.txt"
    moved = _payload(
        await move_tool.ainvoke({"src": str(source), "dst": str(destination)})
    )
    assert moved["moved"] is True
    assert not source.exists() and destination.exists()

    with pytest.raises(ToolException, match="already exists"):
        await move_tool.ainvoke({"src": str(destination), "dst": str(destination)})

    copied = _payload(
        await copy_tool.ainvoke(
            {
                "src": str(destination),
                "dst": str(tmp_path / "copy.txt"),
            }
        )
    )
    assert copied["bytes"] == len("payload")

    with pytest.raises(ToolException, match="too large"):
        await copy_tool.ainvoke(
            {
                "src": str(destination),
                "dst": str(tmp_path / "huge.txt"),
                "max_bytes": 1,
            }
        )

    with pytest.raises(ToolException, match="share one allowed root"):
        await move_tool.ainvoke(
            {"src": str(destination), "dst": str(Path.home() / ".orya" / "escape.txt")}
        )


async def test_chmod_allowlist_and_symbolic_modes(tmp_path: Path):
    target = tmp_path / "run.sh"
    target.write_text("#!/bin/sh\n")

    result = _payload(await chmod_tool.ainvoke({"path": str(target), "mode": "+x"}))
    assert result["mode"] == "+x"
    assert result["previous_mode"].startswith("0o")

    await chmod_tool.ainvoke({"path": str(target), "mode": "-x"})
    removed = _payload(
        await chmod_tool.ainvoke({"path": str(target), "mode": "u+x,g+x"})
    )
    assert removed["mode"] == "u+x,g+x"

    with pytest.raises(ToolException, match="Refused mode"):
        await chmod_tool.ainvoke({"path": str(target), "mode": "777"})
    with pytest.raises(ToolException, match="Recursive"):
        await chmod_tool.ainvoke({"path": str(target), "mode": "+x", "recursive": True})


def test_permissions_gate_file_ops(tmp_path: Path):
    strict = PermissionPolicy("strict", config=PermissionConfig.default())
    for name in ("delete", "mkdir", "move", "copy", "chmod"):
        args = {"path": str(tmp_path / "x"), "mode": "+x"}
        assert strict.check({"name": name, "args": args}).action == "ask"
    assert (
        strict.check({"name": "list", "args": {"dir_path": str(tmp_path)}}).action
        == "allow"
    )
    assert strict.check({"name": "find", "args": {"pattern": "*.py"}}).action == "allow"

    assert (
        strict.check({"name": "chmod", "args": {"path": "x", "mode": "777"}}).action
        == "deny"
    )
    strict.record_session_allow("chmod")
    assert (
        strict.check({"name": "chmod", "args": {"path": "x", "mode": "777"}}).action
        == "deny"
    )

    protected = tmp_path / "AGENTS.md"
    decision = strict.check({"name": "delete", "args": {"path": str(protected)}})
    assert decision.action == "ask" and decision.no_persist is True


async def test_delete_protected_file_after_explicit_approval(tmp_path: Path):
    protected = tmp_path / "AGENTS.md"
    protected.write_text("instructions")
    refused = _payload(await delete_tool.ainvoke({"path": str(protected)}))
    assert refused["status"] == "refused"
    assert protected.exists()

    approve_protected_file(protected)
    allowed = _payload(await delete_tool.ainvoke({"path": str(protected)}))
    assert allowed["deleted"] is True
    assert not protected.exists()


def test_prompt_prefers_read_over_cat():
    assert "Prefer `read` over shell `cat`" in _BEHAVIOR_RULES_BLOCK
    assert "prefer `glob`/`grep`" in _BEHAVIOR_RULES_BLOCK
