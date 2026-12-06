"""Unit tests for P-38 — server-side slash command registry."""

from __future__ import annotations

import pytest

from app.core.slash import (
    MAX_ARGS_CHARS,
    SlashRegistry,
    build_default_registry,
    get_slash_registry,
)

EXPECTED = (
    "review",
    "explain",
    "audit",
    "plan",
    "compare",
    "check",
    "history",
    "component",
)


def test_resolve_known_and_unknown() -> None:
    registry = build_default_registry()
    assert registry.resolve("/review app/core/graph.py") is not None
    assert registry.resolve("/unknown arg") is None
    assert registry.resolve("review") is None
    assert registry.resolve(None) is None
    assert registry.resolve("") is None


def test_resolved_command_carries_args_and_preset() -> None:
    command = build_default_registry().resolve("/explain app/core/slash.py")
    assert command is not None
    assert command.name == "explain"
    assert command.args == "app/core/slash.py"
    assert "lsp_hover" in command.instruction
    block = command.prompt_block()
    assert block.startswith("## Slash command: /explain")
    assert "app/core/slash.py" in block
    assert command.read_only is True


def test_plan_is_read_only_with_planner_parameters() -> None:
    command = build_default_registry().resolve("/plan refactor the router")
    assert command is not None
    assert command.tier == "small"
    assert command.tool_choice == "none"
    assert command.read_only is True
    assert "Do not execute" in command.instruction


def test_every_builder_returns_a_non_empty_instruction() -> None:
    registry = build_default_registry()
    assert registry.names() == sorted(EXPECTED)
    for name in EXPECTED:
        command = registry.resolve(f"/{name} target")
        assert command is not None
        assert command.instruction.strip()
        assert command.usage.startswith(f"/{name}")


def test_args_are_capped() -> None:
    command = build_default_registry().resolve("/review " + "x" * (MAX_ARGS_CHARS + 50))
    assert command is not None
    assert len(command.args) == MAX_ARGS_CHARS


def test_registry_rejects_empty_name_and_can_reregister() -> None:
    registry = SlashRegistry()
    with pytest.raises(ValueError, match="must not be empty"):
        registry.register("", lambda args: None)
    registry.register(
        "custom",
        lambda args: build_default_registry().resolve("/review " + args),
    )
    assert registry.names() == ["custom"]


def test_describe_exposes_metadata_for_ui() -> None:
    described = get_slash_registry().describe()
    assert len(described) == len(EXPECTED)
    assert {item["name"] for item in described} == set(EXPECTED)
    assert all(item["usage"].startswith("/") for item in described)
