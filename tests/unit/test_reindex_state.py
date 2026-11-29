"""Unit tests for P-05 — ``app.core.reindex_state`` checkpoints."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.cache import MemoryCache, get_cache, set_cache
from app.core.config import clear_settings_cache
from app.core.reindex_state import clear_state, load_state, save_state


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    set_cache(MemoryCache())
    clear_settings_cache()
    yield
    clear_settings_cache()
    set_cache(None)


async def test_checkpoint_roundtrip_and_clear(tmp_path: Path):
    assert await load_state(tmp_path, "sha-1", 1) is None

    await save_state(tmp_path, "sha-1", 1, done=["a.py", "b.py"], next_index=2)
    state = await load_state(tmp_path, "sha-1", 1)

    assert state is not None
    assert state.head == "sha-1"
    assert state.done == ["a.py", "b.py"]
    assert state.next_index == 2

    await clear_state(tmp_path, "sha-1", 1)
    assert await load_state(tmp_path, "sha-1", 1) is None


async def test_checkpoints_are_scoped_to_head_and_depth(tmp_path: Path):
    await save_state(tmp_path, "sha-1", 1, done=["a.py"], next_index=1)

    assert await load_state(tmp_path, "sha-2", 1) is None
    assert await load_state(tmp_path, "sha-1", 2) is None


async def test_malformed_checkpoint_is_a_miss(tmp_path: Path):
    from app.core.reindex_state import _state_key

    await get_cache().set(_state_key(tmp_path, "sha-1", 1), "{not json", ttl=60)

    assert await load_state(tmp_path, "sha-1", 1) is None
