"""YAML frontmatter parsing for AGENTS.md (P-27).

A YAML scalar that is not a mapping is an error, never a silently ignored
frontmatter (the opencode ``invalid YAML silently ignored`` regression). One
sanitizing retry is attempted before reporting :class:`FrontmatterError`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_HEADING_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


class FrontmatterError(ValueError):
    """Frontmatter could not be parsed as a mapping."""

    def __init__(self, filename: str | Path, message: str, snippet: str = "") -> None:
        self.filename = Path(filename)
        self.snippet = snippet
        detail = f"{self.filename}: {message}"
        if snippet:
            detail = f"{detail}\n{snippet}"
        super().__init__(detail)


@dataclass(frozen=True)
class FrontmatterResult:
    """Parsed metadata, remaining body and a guaranteed non-empty description."""

    frontmatter: dict[str, Any]
    body: str
    description: str
    name: str


def split_frontmatter(text: str) -> tuple[str, str]:
    """Return ``(yaml_block, body)``; an unclosed block is treated as body."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return "", text
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            return "".join(lines[1:index]), "".join(lines[index + 1 :])
    return "", text


def fallback_sanitization(content: str) -> str:
    """Drop comments/blanks, keep indented continuations, quote unsafe values."""
    result: list[str] = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not stripped.startswith(("-", " ")) and ":" in stripped:
            key, _, value = stripped.partition(":")
            value = value.strip()
            if value and value[0] not in {'"', "'", "{", "[", "|", ">"}:
                if ":" in value or value.lower() in {
                    "true",
                    "false",
                    "null",
                    "yes",
                    "no",
                }:
                    result.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
                    continue
        result.append(line)
    return "\n".join(result)


def first_heading(body: str) -> str:
    """First Markdown ``#`` heading, used as a description fallback."""
    match = _HEADING_RE.search(body)
    return match.group(1).strip() if match else ""


def parse_frontmatter(text: str, *, filename: str | Path) -> FrontmatterResult:
    """Parse frontmatter, failing loudly when YAML is not a mapping."""
    block, body = split_frontmatter(text)
    snippet = block[:512]
    data: Any = {}
    if block.strip():
        try:
            data = yaml.safe_load(block)
        except yaml.YAMLError:
            try:
                data = yaml.safe_load(fallback_sanitization(block))
            except yaml.YAMLError as retry_exc:
                raise FrontmatterError(
                    filename, "invalid YAML frontmatter", snippet
                ) from retry_exc
        if data is not None and not isinstance(data, dict):
            retry = yaml.safe_load(fallback_sanitization(block))
            if retry is not None and not isinstance(retry, dict):
                raise FrontmatterError(
                    filename,
                    f"frontmatter must be a mapping, got {type(retry).__name__}",
                    snippet,
                )
            data = retry
    description = (
        str(data.get("description") or "").strip() if isinstance(data, dict) else ""
    )
    if not description:
        description = first_heading(body) or Path(filename).stem
    name = (
        str(data.get("name") or Path(filename).stem)
        if isinstance(data, dict)
        else Path(filename).stem
    )
    return FrontmatterResult(
        frontmatter=data if isinstance(data, dict) else {},
        body=body,
        description=description,
        name=name,
    )


__all__ = [
    "FrontmatterError",
    "FrontmatterResult",
    "fallback_sanitization",
    "first_heading",
    "parse_frontmatter",
    "split_frontmatter",
]
