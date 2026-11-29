"""Unit tests for P-04 — ``delete-after-rm`` bash post-hook."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import ToolMessage

from app.core.cache import MemoryCache, set_cache
from app.core.config import clear_settings_cache
from app.core.hooks import HookContext, HookResult
from app.core.oriahs_docids import get_doc_ids, remember_doc_ids
from app.hooks.delete_after_rm import delete_index_after_rm, rm_targets


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config and cache for every test."""
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    set_cache(MemoryCache())
    yield
    set_cache(None)
    clear_settings_cache()


def _context(command: str) -> HookContext:
    return HookContext(
        session_id="s-1",
        tool_name="bash",
        tool_args={"command": command},
        tool_kwargs={},
    )


def _result(exit_code: int) -> HookResult:
    import json

    return HookResult(
        success=True,
        data=ToolMessage(
            content=json.dumps({"exit_code": exit_code, "stdout": ""}),
            tool_call_id="c-1",
            name="bash",
        ),
    )


def _patch_client(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    delete = AsyncMock(return_value=True)
    client = AsyncMock()
    client.delete = delete
    monkeypatch.setattr("app.hooks.delete_after_rm.get_oriahs_client", lambda: client)
    return delete


def test_rm_targets_literal_paths(tmp_path: Path):
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.touch()
    second.touch()

    assert rm_targets(f"rm -f {first}") == [first]
    assert rm_targets(f"rm -rf {first} {second}") == [first, second]
    assert rm_targets(f"rm -- {first}") == [first]
    assert rm_targets(f"del /f {first}") == [first]
    assert rm_targets(f"rm -f {first} && echo done") == [first]


def test_rm_targets_rejects_unsafe_fragments(tmp_path: Path):
    first = tmp_path / "a.py"
    first.touch()

    assert rm_targets("rm $FILE") == []
    assert rm_targets("rm `cat x`") == []
    assert rm_targets(f"rm '{first}'") == []
    assert rm_targets(f"rm {tmp_path}/*.py") == []
    assert rm_targets(f"git rm {first}") == []
    assert rm_targets(f"echo rm {first}") == []
    assert rm_targets("rm -rf /etc/passwd") == []


async def test_hook_deletes_cached_docs_for_successful_rm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    delete = _patch_client(monkeypatch)
    path = tmp_path / "a.py"
    path.touch()
    await remember_doc_ids(path, ["d-1", "d-2"])
    result = _result(0)

    returned = await delete_index_after_rm.execute(_context(f"rm -f {path}"), result)

    assert returned is result
    assert delete.await_count == 2
    assert await get_doc_ids(path) == []


async def test_hook_ignores_failed_bash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    delete = _patch_client(monkeypatch)
    path = tmp_path / "a.py"
    path.touch()
    await remember_doc_ids(path, ["d-3"])

    await delete_index_after_rm.execute(_context(f"rm -f {path}"), _result(1))

    delete.assert_not_awaited()
    assert await get_doc_ids(path) == ["d-3"]


async def test_hook_respects_kill_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    delete = _patch_client(monkeypatch)
    monkeypatch.setenv("ORYA_ORIAHS_DELETE_ON_RM_ENABLED", "false")
    clear_settings_cache()
    path = tmp_path / "a.py"
    path.touch()
    await remember_doc_ids(path, ["d-4"])

    await delete_index_after_rm.execute(_context(f"rm -f {path}"), _result(0))

    delete.assert_not_awaited()


async def test_hook_swallows_backend_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    delete = AsyncMock(side_effect=RuntimeError("backend down"))
    client = AsyncMock()
    client.delete = delete
    monkeypatch.setattr("app.hooks.delete_after_rm.get_oriahs_client", lambda: client)
    path = tmp_path / "a.py"
    path.touch()
    await remember_doc_ids(path, ["d-5"])

    await delete_index_after_rm.execute(_context(f"rm -f {path}"), _result(0))

    delete.assert_awaited_once_with("d-5")
    assert await get_doc_ids(path) == []
