"""Slash commands (P-38): UI-layer presets resolved on the server.

Commands are ordinary chat turns. A client sends the command text, the
server resolves it through :class:`SlashRegistry` and appends the builder's
instruction as a dynamic system-prompt block after the cacheable prefix.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_SLASH_RE = re.compile(r"^/(?P<name>[a-z][a-z0-9_-]*)(?:\s+(?P<args>.*))?$", re.DOTALL)
MAX_ARGS_CHARS = 4096

Builder = Callable[[str], "SlashCommand"]


@dataclass(frozen=True)
class SlashCommand:
    """One resolved command: a preset instruction plus turn parameters."""

    name: str
    args: str = ""
    instruction: str = ""
    usage: str = ""
    tier: str | None = None
    tool_choice: str | None = None
    read_only: bool = False

    def prompt_block(self) -> str:
        """Render the one-turn preset appended to the system prompt."""
        lines = [f"## Slash command: /{self.name}"]
        if self.args:
            lines.append(f"Arguments: {self.args}")
        lines.append(self.instruction)
        return "\n".join(lines)


class SlashRegistry:
    """Name-to-builder registry shared by every UI transport."""

    def __init__(self) -> None:
        self._builders: dict[str, Builder] = {}

    def register(self, name: str, builder: Builder) -> None:
        """Register a builder under ``name`` (leading slash is optional)."""
        key = name.strip().lstrip("/").lower()
        if not key:
            raise ValueError("slash command name must not be empty")
        self._builders[key] = builder

    def resolve(self, text: str | None) -> SlashCommand | None:
        """Parse ``/<name> [args]``; unknown commands resolve to ``None``."""
        if not text:
            return None
        match = _SLASH_RE.match(text.strip())
        if match is None:
            return None
        builder = self._builders.get(match.group("name"))
        if builder is None:
            return None
        args = (match.group("args") or "").strip()
        if len(args) > MAX_ARGS_CHARS:
            args = args[:MAX_ARGS_CHARS]
        return builder(args)

    def names(self) -> list[str]:
        """Return registered command names in stable order."""
        return sorted(self._builders)

    def describe(self) -> list[dict[str, Any]]:
        """Return metadata used by UI autocomplete menus."""
        return [
            {
                "name": name,
                "usage": command.usage,
                "description": command.instruction[:160],
                "read_only": command.read_only,
            }
            for name in self.names()
            for command in [self._builders[name]("")]
        ]


def _command(
    name: str,
    usage: str,
    instruction: str,
    *,
    tier: str | None = None,
    tool_choice: str | None = None,
    read_only: bool = False,
) -> Builder:
    def build(args: str) -> SlashCommand:
        text = instruction
        if args:
            text += f"\nTarget: {args}"
        return SlashCommand(
            name=name,
            args=args,
            instruction=text,
            usage=usage,
            tier=tier,
            tool_choice=tool_choice,
            read_only=read_only,
        )

    return build


def build_default_registry() -> SlashRegistry:
    """Register the eight P-38 commands."""
    registry = SlashRegistry()
    registry.register(
        "review",
        _command(
            "review",
            "/review [path|diff]",
            "Review the target code. Find bugs, missing tests and security "
            "problems. Use read/grep/git diff/lsp_diagnostics where available. "
            "Return a list of findings, each with a severity (critical/high/"
            "medium/low), file path, line and a concrete fix.",
            read_only=True,
        ),
    )
    registry.register(
        "explain",
        _command(
            "explain",
            "/explain [path|symbol]",
            "Explain the target code structurally: purpose, control flow, "
            "inputs/outputs and key dependencies. Use read plus lsp_hover/"
            "lsp_definition when available. Do not modify files.",
            read_only=True,
        ),
    )
    registry.register(
        "audit",
        _command(
            "audit",
            "/audit",
            "Audit project dependencies for known vulnerabilities. Use the "
            "pkg audit tool (npm audit / pip-audit) and report a concise table "
            "of package, severity, advisory and suggested upgrade. Do not "
            "install or upgrade anything without approval.",
        ),
    )
    registry.register(
        "plan",
        _command(
            "plan",
            "/plan [task]",
            "Planner mode. Produce a step-by-step implementation plan only: "
            "files to touch, seams to reuse, tests and verification order. "
            "Do not execute the plan and do not call tools.",
            tier="small",
            tool_choice="none",
            read_only=True,
        ),
    )
    registry.register(
        "compare",
        _command(
            "compare",
            "/compare [a b]",
            "Compare the two targets (files or git refs). Use git diff for "
            "code changes and add a structural comparison: API, behavior, "
            "error handling and tests. Summarize the material differences.",
            read_only=True,
        ),
    )
    registry.register(
        "check",
        _command(
            "check",
            "/check [focus]",
            "Check the target with the requested focus (types, tests, style "
            "or all). Use lsp_diagnostics and run the relevant tests via bash. "
            "Report concrete failures with file/line and a fix.",
        ),
    )
    registry.register(
        "history",
        _command(
            "history",
            "/history [n]",
            "Summarize the last n commits using git log. Group them by theme, "
            "note behavior changes and call out anything needing follow-up. "
            "Read-only: do not change the repository.",
            read_only=True,
        ),
    )
    registry.register(
        "component",
        _command(
            "component",
            "/component [name]",
            "Generate a new component from the target name. Follow repository "
            "conventions (React/TypeScript for the Next.js UI), keep it small "
            "and typed, and write it through the existing write tool so the "
            "normal permission gate applies. Include a focused test.",
        ),
    )
    return registry


@lru_cache(maxsize=1)
def get_slash_registry() -> SlashRegistry:
    """Return the process-wide registry (builders are pure, no config I/O)."""
    return build_default_registry()
