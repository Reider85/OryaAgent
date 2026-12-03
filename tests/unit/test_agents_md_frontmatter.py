"""Unit tests for P-27 AGENTS.md frontmatter parsing."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.core.agents_md.frontmatter import (
    FrontmatterError,
    fallback_sanitization,
    parse_frontmatter,
    split_frontmatter,
)


def test_valid_frontmatter(tmp_path: Path):
    text = "---\nname: reviewer\ndescription: Review code\n---\n# Body\ncontent"
    result = parse_frontmatter(text, filename=tmp_path / "AGENTS.md")

    assert result.frontmatter == {"name": "reviewer", "description": "Review code"}
    assert result.name == "reviewer"
    assert result.description == "Review code"
    assert result.body.startswith("# Body")


def test_skill_true_is_sanitized(tmp_path: Path):
    assert yaml.safe_load("skill:true") == "skill:true"
    sanitized = fallback_sanitization("skill:true")
    assert sanitized == 'skill: "true"'
    result = parse_frontmatter(
        "---\nskill:true\n---\nbody", filename=tmp_path / "AGENTS.md"
    )
    assert result.frontmatter == {"skill": "true"}


def test_broken_yaml_raises_with_filename_and_snippet(tmp_path: Path):
    text = "---\nname: [unclosed\n---\nbody"
    with pytest.raises(FrontmatterError) as exc_info:
        parse_frontmatter(text, filename=tmp_path / "AGENTS.md")

    assert "AGENTS.md" in str(exc_info.value)
    assert "unclosed" in exc_info.value.snippet


def test_empty_frontmatter_and_description_fallback(tmp_path: Path):
    result = parse_frontmatter(
        "---\n---\n# Heading\nbody", filename=tmp_path / "AGENTS.md"
    )
    assert result.frontmatter == {}
    assert result.description == "Heading"
    assert result.name == "AGENTS"

    plain = parse_frontmatter("plain body", filename=tmp_path / "AGENT.md")
    assert plain.frontmatter == {}
    assert plain.description == "AGENT"


def test_split_frontmatter_unclosed_block(tmp_path: Path):
    block, body = split_frontmatter("---\nname: x\nbody")
    assert block == ""
    assert body.startswith("---")
