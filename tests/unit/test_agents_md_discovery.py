"""Unit tests for P-27 AGENTS.md source discovery."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.agents_md.discovery import discover_sources
from app.core.agents_md.models import DiscoverOptions
from app.core.config import clear_settings_cache


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    yield
    clear_settings_cache()


def _options(root: Path, **kwargs) -> DiscoverOptions:
    base = {
        "cwd": root,
        "worktree_root": root,
        "global_dirs": [],
    }
    base.update(kwargs)
    return DiscoverOptions(**base)


async def test_nearest_project_file_wins(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("root", encoding="utf-8")
    nested = tmp_path / "sub" / "deep"
    nested.mkdir(parents=True)
    (tmp_path / "sub" / "AGENTS.md").write_text("near", encoding="utf-8")

    sources, warnings = await discover_sources(_options(tmp_path, cwd=nested))

    assert warnings == []
    assert [source.path for source in sources] == [tmp_path / "sub" / "AGENTS.md"]
    assert sources[0].origin == "project"
    assert sources[0].trusted is False
    assert sources[0].root == tmp_path


async def test_no_files_and_disabled_project(tmp_path: Path):
    sources, warnings = await discover_sources(_options(tmp_path, disable_project=True))
    assert sources == []
    assert warnings == []

    (tmp_path / "CLAUDE.md").write_text("x", encoding="utf-8")
    sources, _ = await discover_sources(_options(tmp_path))
    assert [source.path for source in sources] == [tmp_path / "CLAUDE.md"]


async def test_global_source_precedes_project(tmp_path: Path):
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    (global_dir / "AGENTS.md").write_text("global", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("project", encoding="utf-8")

    sources, _ = await discover_sources(_options(tmp_path, global_dirs=[global_dir]))

    assert [source.origin for source in sources] == ["global", "project"]
    assert sources[0].trusted is True
    assert sources[0].root is None


async def test_config_globs_dedup_and_trust(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("project", encoding="utf-8")
    extra = tmp_path / "extra.md"
    extra.write_text("extra", encoding="utf-8")
    outside = tmp_path.parent / f"outside-{tmp_path.name}.md"
    outside.write_text("outside", encoding="utf-8")
    try:
        sources, _ = await discover_sources(
            _options(
                tmp_path,
                instruction_globs=("extra.md", str(outside)),
            )
        )
        paths = {source.path for source in sources}
        assert paths == {tmp_path / "AGENTS.md", extra, outside}
        assert len(sources) == 3
        by_path = {source.path: source for source in sources}
        assert by_path[tmp_path / "AGENTS.md"].trusted is False
        assert by_path[extra].trusted is False
        assert by_path[outside].trusted is True
    finally:
        outside.unlink(missing_ok=True)


async def test_home_glob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    agents = home / "agents"
    agents.mkdir(parents=True)
    target = agents / "custom.md"
    target.write_text("home", encoding="utf-8")
    monkeypatch.setattr(
        os.path,
        "expanduser",
        lambda value: str(home) + value[1:] if value.startswith("~") else value,
    )

    sources, warnings = await discover_sources(
        _options(tmp_path, instruction_globs=("~/agents/custom.md",))
    )

    assert warnings == []
    assert [source.path for source in sources] == [target]


async def test_bad_global_dir_is_a_warning(tmp_path: Path):
    broken = tmp_path / "not-a-dir"
    broken.write_text("x", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("project", encoding="utf-8")

    sources, warnings = await discover_sources(_options(tmp_path, global_dirs=[broken]))

    assert [source.origin for source in sources] == ["project"]
    assert warnings and "not a directory" in warnings[0]
