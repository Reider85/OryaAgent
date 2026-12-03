"""Unit tests for P-27 AGENTS.md reference substitution."""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import SystemMessage

from app.core.agents_md.models import ReaderOptions, SourceRef
from app.core.agents_md.references import attach, substitute
from app.core.cache import MemoryCache, set_cache
from app.core.security import UNTRUSTED_CONTENT_START

OPTS = ReaderOptions(cache_enabled=False)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    set_cache(MemoryCache())
    yield
    set_cache(None)


async def test_nested_file_substitution(tmp_path: Path):
    (tmp_path / "a.md").write_text("see @b.md", encoding="utf-8")
    (tmp_path / "b.md").write_text("nested", encoding="utf-8")
    ref = SourceRef(
        path=tmp_path / "a.md", origin="project", trusted=False, root=tmp_path
    )

    result = await substitute("see @b.md", ref, OPTS)

    assert result == "see nested"


async def test_circular_reference_is_reported(tmp_path: Path):
    (tmp_path / "a.md").write_text("@b.md", encoding="utf-8")
    (tmp_path / "b.md").write_text("@a.md", encoding="utf-8")
    ref = SourceRef(
        path=tmp_path / "a.md", origin="project", trusted=False, root=tmp_path
    )
    errors: list[str] = []

    result = await substitute("@b.md", ref, OPTS, errors=errors)

    assert "[circular reference skipped]" in result
    assert any("circular" in error for error in errors)


async def test_untrusted_cannot_escape_root(tmp_path: Path):
    outside = tmp_path.parent / f"secret-{tmp_path.name}.md"
    outside.write_text("secret", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    (root / "AGENTS.md").write_text(f"read @{outside}", encoding="utf-8")
    ref = SourceRef(path=root / "AGENTS.md", origin="project", trusted=False, root=root)
    errors: list[str] = []
    try:
        result = await substitute(f"read @{outside}", ref, OPTS, errors=errors)
        assert "[blocked:" in result
        assert any("outside source root" in error for error in errors)
    finally:
        outside.unlink(missing_ok=True)


async def test_missing_reference_is_not_fatal(tmp_path: Path):
    ref = SourceRef(path=tmp_path / "AGENTS.md", origin="global", trusted=True)
    errors: list[str] = []

    result = await substitute("see @missing.md", ref, OPTS, errors=errors)

    assert "[missing:" in result
    assert errors


async def test_shell_only_for_trusted_sources(tmp_path: Path):
    trusted = SourceRef(path=tmp_path / "AGENTS.md", origin="global", trusted=True)
    untrusted = SourceRef(
        path=tmp_path / "AGENTS.md", origin="project", trusted=False, root=tmp_path
    )

    output = await substitute("!`echo hello`", trusted, OPTS)
    blocked = await substitute("!`echo hello`", untrusted, OPTS)

    assert "hello" in output
    assert UNTRUSTED_CONTENT_START in output
    assert blocked == "[shell substitution disabled for untrusted source]"


async def test_attach_once_per_message(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("instructions", encoding="utf-8")
    target = tmp_path / "main.py"
    target.write_text("pass", encoding="utf-8")
    claims: dict[str, set[str]] = {}

    first = await attach([], target, "msg-1", claims=claims, opts=OPTS)
    second = await attach(first, target, "msg-1", claims=claims, opts=OPTS)

    assert len(first) == 1
    assert isinstance(first[0], SystemMessage)
    assert "instructions" in first[0].content
    assert second == first
    assert len(claims["msg-1"]) == 1
