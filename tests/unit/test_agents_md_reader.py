"""Unit tests for the P-27 AGENTS.md safe reader."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from app.core.agents_md.models import ReaderOptions, SourceRef
from app.core.agents_md.reader import read_source
from app.core.cache import MemoryCache, set_cache


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    set_cache(MemoryCache())
    yield
    set_cache(None)


async def test_read_result_metadata(tmp_path: Path):
    path = tmp_path / "AGENTS.md"
    payload = b"# Project\nhello"
    path.write_bytes(payload)
    ref = SourceRef(path=path, origin="project", trusted=False, root=tmp_path)

    result = await read_source(ref, ReaderOptions())

    assert result.error is None
    assert result.content == payload.decode()
    assert result.size == len(payload)
    assert result.hash == hashlib.sha1(payload).hexdigest()
    assert result.truncated is False
    assert result.mtime == pytest.approx(path.stat().st_mtime)


async def test_truncation_is_not_an_error(tmp_path: Path):
    path = tmp_path / "AGENTS.md"
    payload = b"0123456789" * 10
    path.write_bytes(payload)
    ref = SourceRef(path=path, origin="project", trusted=False, root=tmp_path)

    result = await read_source(ref, ReaderOptions(max_per_file_bytes=25))

    assert result.error is None
    assert result.truncated is True
    assert result.size == len(payload)
    assert result.content == payload[:25].decode()
    assert result.hash == hashlib.sha1(payload[:25]).hexdigest()


async def test_untrusted_source_cannot_escape_root(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "secret.md"
    outside.write_text("secret", encoding="utf-8")
    ref = SourceRef(path=outside, origin="project", trusted=False, root=root)

    result = await read_source(ref, ReaderOptions())

    assert result.error is not None
    assert "outside source root" in result.error
    assert result.content == ""


async def test_trusted_source_may_live_outside_root(tmp_path: Path):
    outside = tmp_path.parent / f"trusted-{tmp_path.name}.md"
    outside.write_text("trusted", encoding="utf-8")
    try:
        result = await read_source(
            SourceRef(path=outside, origin="global", trusted=True), ReaderOptions()
        )
        assert result.content == "trusted"
    finally:
        outside.unlink(missing_ok=True)


async def test_mtime_change_invalidates_cache(tmp_path: Path):
    path = tmp_path / "AGENTS.md"
    path.write_text("first", encoding="utf-8")
    ref = SourceRef(path=path, origin="global", trusted=True)
    first = await read_source(ref, ReaderOptions())
    assert first.content == "first"

    path.write_text("second", encoding="utf-8")
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 10))
    second = await read_source(ref, ReaderOptions())

    assert second.content == "second"
    assert second.hash != first.hash
