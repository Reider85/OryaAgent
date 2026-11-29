"""Unit tests for P-02 — debounced post-write OriaHS reindexing (B-10 hook)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import clear_settings_cache
from app.core.hooks import HookResult, get_hook_executor, get_hook_registry
from app.core.oriahs_client import ORIAHS_FALLBACK_MESSAGE
from app.hooks.reindex_on_write import _pending, schedule_reindex

INDEX_TOOL_SEAM = "app.tools.oriahs_index.oriahs_index"


def _fake_index_tool(result: str = "") -> MagicMock:
    """Patchable stand-in — the real StructuredTool rejects attribute patches."""
    fake = MagicMock()
    fake.ainvoke = AsyncMock(return_value=result)
    return fake


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config and drain any scheduled task between tests."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("ORIAHS_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    for task in list(_pending.values()):
        task.cancel()
    _pending.clear()
    clear_settings_cache()


async def _drain() -> None:
    """Wait for every scheduled reindex task to settle."""
    for _ in range(20):
        tasks = list(_pending.values())
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)


def _post_hook_result() -> HookResult:
    return HookResult(success=True, data="written")


def test_post_write_hooks_are_registered():
    registry = get_hook_registry()
    assert any(
        hook.name == "reindex_after_write" for hook in registry.get_post_hooks("write")
    )
    assert any(
        hook.name == "reindex_after_edit" for hook in registry.get_post_hooks("edit")
    )


async def test_three_writes_collapse_into_one_index_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("ORYA_ORIAHS_INDEX_DEBOUNCE_S", "0.05")
    clear_settings_cache()
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    indexed = _fake_index_tool()

    with patch(INDEX_TOOL_SEAM, indexed):
        for _ in range(3):
            await schedule_reindex(str(target))
        await _drain()

    assert indexed.ainvoke.await_count == 1
    assert indexed.ainvoke.await_args.args[0] == {"path": str(target)}


async def test_disabled_kill_switch_schedules_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("ORYA_ORIAHS_INDEX_ENABLED", "false")
    clear_settings_cache()
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    indexed = _fake_index_tool()

    with patch(INDEX_TOOL_SEAM, indexed):
        await schedule_reindex(str(target))
        await _drain()

    indexed.ainvoke.assert_not_awaited()


async def test_non_indexable_file_is_skipped(tmp_path: Path):
    target = tmp_path / "notes.log"
    target.write_text("text\n", encoding="utf-8")
    indexed = _fake_index_tool()

    with patch(INDEX_TOOL_SEAM, indexed):
        await schedule_reindex(str(target))
        await _drain()

    indexed.ainvoke.assert_not_awaited()


async def test_index_failure_never_fails_the_write(tmp_path: Path):
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")

    failing = _fake_index_tool()
    failing.ainvoke = AsyncMock(side_effect=RuntimeError)

    with patch(INDEX_TOOL_SEAM, failing):
        result = await get_hook_executor().execute_post_hooks(
            session_id="session-1",
            tool_name="write",
            tool_args={"path": str(target)},
            tool_kwargs={},
            tool_result=_post_hook_result(),
        )
        await _drain()

    assert result.success is True
    failing.ainvoke.assert_awaited_once()


async def test_edit_hook_schedules_indexing(tmp_path: Path):
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    indexed = _fake_index_tool(ORIAHS_FALLBACK_MESSAGE)

    with patch(INDEX_TOOL_SEAM, indexed):
        result = await get_hook_executor().execute_post_hooks(
            session_id="session-1",
            tool_name="edit",
            tool_args={"path": str(target)},
            tool_kwargs={},
            tool_result=_post_hook_result(),
        )
        await _drain()

    assert result.success is True
    indexed.ainvoke.assert_awaited_once()
