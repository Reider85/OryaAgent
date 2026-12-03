"""Unit tests for the P-27 AGENTS.md public API."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.agents_md.api import parse_agents_md, parse_options_for_workspace
from app.core.agents_md.models import DiscoverOptions, ParseOptions
from app.core.cache import MemoryCache, set_cache
from app.core.config import clear_settings_cache, get_settings


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    set_cache(MemoryCache())
    yield
    set_cache(None)
    clear_settings_cache()


def _options(
    root: Path, *, include_frontmatter: bool = False, globs=()
) -> ParseOptions:
    return ParseOptions(
        discover=DiscoverOptions(
            cwd=root,
            worktree_root=root,
            global_dirs=[],
            instruction_globs=tuple(globs),
        ),
        include_frontmatter=include_frontmatter,
    )


async def test_happy_path(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("# Root\nuse read", encoding="utf-8")
    nested = tmp_path / "pkg"
    nested.mkdir()
    (nested / "AGENTS.md").write_text("# Pkg\nuse edit", encoding="utf-8")

    result = await parse_agents_md(_options(nested))

    assert result.errors == ()
    assert len(result.sources) == 1
    assert "Instructions from:" in result.system_prompt
    assert "use edit" in result.system_prompt
    assert result.sources[0].description == "Pkg"


async def test_global_and_project_merge_in_order(tmp_path: Path):
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    (global_dir / "AGENTS.md").write_text("global rules", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("project rules", encoding="utf-8")
    options = ParseOptions(
        discover=DiscoverOptions(
            cwd=tmp_path,
            worktree_root=tmp_path,
            global_dirs=[global_dir],
        )
    )

    result = await parse_agents_md(options)

    assert [source.ref.origin for source in result.sources] == ["global", "project"]
    assert result.system_prompt.index("global rules") < result.system_prompt.index(
        "project rules"
    )


async def test_broken_yaml_is_visible_in_errors(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text(
        "---\nname: [unclosed\n---\nbody survives", encoding="utf-8"
    )
    seen: list[str] = []

    result = await parse_agents_md(_options(tmp_path), on_error=seen.append)

    assert result.errors
    assert seen
    assert "body survives" in result.system_prompt


async def test_untrusted_file_reference_outside_root_is_blocked(tmp_path: Path):
    outside = tmp_path.parent / f"passwd-{tmp_path.name}.md"
    outside.write_text("secret", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(f"read @{outside}", encoding="utf-8")
    try:
        result = await parse_agents_md(_options(tmp_path))
        assert "secret" not in result.system_prompt
        assert "[blocked:" in result.system_prompt
    finally:
        outside.unlink(missing_ok=True)


async def test_include_frontmatter(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text(
        "---\nname: reviewer\n---\nbody", encoding="utf-8"
    )

    plain = await parse_agents_md(_options(tmp_path))
    with_metadata = await parse_agents_md(_options(tmp_path, include_frontmatter=True))

    assert "---" not in plain.system_prompt
    assert "name: reviewer" in with_metadata.system_prompt


async def test_options_from_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_AGENTS_MD_MAX_FILE_BYTES", "64")
    clear_settings_cache()
    assert get_settings().agents_md_max_file_bytes == 64

    options = parse_options_for_workspace(tmp_path)

    assert options.reader.max_per_file_bytes == 64
    assert options.discover.global_dirs == [get_settings().agents_md_global_dir]


async def test_empty_workspace_reports_error(tmp_path: Path):
    result = await parse_agents_md(_options(tmp_path))
    assert result.system_prompt == ""
    assert result.errors
