"""Unit tests for P-04 — the ``path → doc_id`` cache seam."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.cache import MemoryCache, get_cache, set_cache
from app.core.config import clear_settings_cache
from app.core.oriahs_docids import (
    _key_and_path,
    forget_doc_ids,
    get_doc_ids,
    remember_doc_ids,
)


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config and install a fresh in-memory cache."""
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


async def test_remember_get_and_forget(tmp_path: Path):
    path = tmp_path / "a.py"
    await remember_doc_ids(path, ["d-1", "d-2", None])

    assert await get_doc_ids(path) == ["d-1", "d-2"]

    await forget_doc_ids(path)
    assert await get_doc_ids(path) == []


async def test_forget_also_drops_cached_results_for_path(tmp_path: Path):
    path = tmp_path / "b.py"
    key, normalized = _key_and_path(path)
    await get_cache().set(key, "cached", path=normalized)
    await remember_doc_ids(path, ["d-3"])

    await forget_doc_ids(path)

    assert await get_cache().get(key) is None


async def test_malformed_cache_payload_is_a_miss(tmp_path: Path):
    path = tmp_path / "c.py"
    key, _ = _key_and_path(path)
    await get_cache().set(key, "not json")

    assert await get_doc_ids(path) == []


async def test_broken_cache_never_breaks_indexing(tmp_path: Path):
    class BrokenCache:
        async def get(self, key: str) -> str | None:
            raise RuntimeError("down")

        async def set(self, key: str, value: str, ttl=None, *, path=None) -> None:
            raise RuntimeError("down")

    set_cache(BrokenCache())

    await remember_doc_ids(tmp_path / "d.py", ["d-4"])
    assert await get_doc_ids(tmp_path / "d.py") == []
    await forget_doc_ids(tmp_path / "d.py")
