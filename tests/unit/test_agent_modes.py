"""Unit tests for P-39 — agent modes, read-only allowlist and ContextVar."""

from __future__ import annotations

import pytest

from app.core.agent_modes import (
    AGENT_MODES,
    DEFAULT_AGENT_MODE,
    READ_ONLY_TOOLS,
    agent_mode_scope,
    current_agent_mode,
    filter_tools_for_mode,
    mode_allows_tool,
    mode_block,
    modes_info,
    normalize_agent_mode,
    reset_agent_mode,
    set_agent_mode,
)
from app.core.prompt import mode_block as prompt_mode_block
from app.core.tools import get_tools

#: Strict read-only subset of the canonical 38-tool registry (P-39).
EXPECTED_READ_ONLY = frozenset(
    {
        "read",
        "grep",
        "glob",
        "list",
        "find",
        "oriahs_health",
        "oriahs_search",
        "code_chunker",
        "oriahs_wait_index",
        "memory_search",
        "lsp_hover",
        "lsp_definition",
        "lsp_references",
        "lsp_symbol_search",
        "lsp_diagnostics",
        "lsp_code_action",
        "lsp_call_hierarchy",
        "web_search",
        "web_fetch",
        "todo_write",
        "todo_read",
        "task",
    }
)


def test_constants_and_modes_info():
    assert AGENT_MODES == ("build", "plan", "architect")
    assert DEFAULT_AGENT_MODE == "build"
    info = modes_info()
    assert [item["id"] for item in info] == ["build", "plan", "architect"]
    for item in info:
        assert set(item) == {"id", "label", "description", "read_only"}
        assert item["label"]
        assert item["description"]
    assert [item["read_only"] for item in info] == [False, True, True]
    # Callers cannot mutate the module metadata through the returned dicts.
    info[0]["label"] = "mutated"
    assert modes_info()[0]["label"] != "mutated"


def test_normalize_agent_mode():
    assert normalize_agent_mode(None) == "build"
    assert normalize_agent_mode("") == "build"
    assert normalize_agent_mode("   ") == "build"
    assert normalize_agent_mode("BUILD") == "build"
    assert normalize_agent_mode(" Plan ") == "plan"
    assert normalize_agent_mode("ARCHITECT") == "architect"
    with pytest.raises(ValueError, match="Unknown agent mode"):
        normalize_agent_mode("admin")
    with pytest.raises(ValueError, match="Unknown agent mode"):
        normalize_agent_mode("execute")


def test_mode_allows_tool_for_all_38_tools():
    tools = get_tools()
    assert len(tools) == 38
    names = [tool.name for tool in tools]
    assert READ_ONLY_TOOLS == EXPECTED_READ_ONLY
    assert mode_allows_tool("build", "write") is True
    assert mode_allows_tool("plan", "write") is False
    assert mode_allows_tool("architect", "write") is False
    for name in names:
        assert mode_allows_tool("build", name) is True
        expected = name in EXPECTED_READ_ONLY
        assert mode_allows_tool("plan", name) is expected
        assert mode_allows_tool("PLAN", name) is expected
        assert mode_allows_tool("architect", name) is expected


def test_unknown_tool_name_denied_in_read_only_modes():
    assert mode_allows_tool("plan", "brand_new_tool") is False
    assert mode_allows_tool("architect", "brand_new_tool") is False
    assert mode_allows_tool("build", "brand_new_tool") is True


def test_filter_tools_for_mode_preserves_order_and_set():
    tools = get_tools()
    names = [tool.name for tool in tools]

    build = filter_tools_for_mode(tools, "build")
    assert build == tools
    assert [tool.name for tool in build] == names
    assert build is not tools

    plan = filter_tools_for_mode(tools, "plan")
    architect = filter_tools_for_mode(tools, "architect")
    expected = [name for name in names if name in EXPECTED_READ_ONLY]
    assert [tool.name for tool in plan] == expected
    assert [tool.name for tool in architect] == expected
    for forbidden in (
        "write",
        "edit",
        "bash",
        "pkg",
        "delete",
        "mkdir",
        "move",
        "copy",
        "chmod",
        "git",
    ):
        assert forbidden not in [tool.name for tool in plan]
        assert forbidden not in [tool.name for tool in architect]


def test_agent_mode_scope_restores_default_and_nested_scopes():
    assert current_agent_mode() == "build"
    with agent_mode_scope("plan"):
        assert current_agent_mode() == "plan"
        with agent_mode_scope("ARCHITECT"):
            assert current_agent_mode() == "architect"
        assert current_agent_mode() == "plan"
    assert current_agent_mode() == "build"


def test_agent_mode_scope_restores_on_exception():
    with pytest.raises(RuntimeError), agent_mode_scope("plan"):
        assert current_agent_mode() == "plan"
        raise RuntimeError("boom")
    assert current_agent_mode() == "build"


def test_set_agent_mode_token_reset():
    token = set_agent_mode("architect")
    try:
        assert current_agent_mode() == "architect"
    finally:
        reset_agent_mode(token)
    assert current_agent_mode() == "build"


def test_mode_block_build_is_empty():
    assert mode_block("build") == ""
    assert prompt_mode_block is mode_block
    with agent_mode_scope("build"):
        assert mode_block() == ""


def test_mode_block_plan_and_architect_requirements():
    plan = mode_block("plan")
    assert "# Agent Mode: Plan" in plan
    assert "read-only" in plan
    assert "todo_write" in plan
    assert "Do not modify files" in plan or "do not modify files" in plan
    for marker in ("files", "seams", "tests", "verification", "risks"):
        assert marker in plan
    assert "switch to build mode" in plan

    architect = mode_block("architect")
    assert "# Agent Mode: Architect" in architect
    assert "read-only" in architect
    for marker in (
        "context",
        "constraints",
        "trade-offs",
        "recommended design",
        "boundaries",
        "interfaces",
        "data flows",
        "risks",
        "migration/rollout",
        "test strategy",
    ):
        assert marker in architect
    assert "do not write code" in architect
    assert "do not produce a step-by-step implementation plan" in architect
    assert "plan or build" in architect


def test_mode_block_follows_current_context():
    with agent_mode_scope("plan"):
        assert mode_block() == mode_block("plan")
        with agent_mode_scope("architect"):
            assert mode_block() == mode_block("architect")
        assert mode_block() == mode_block("plan")
    assert mode_block() == ""
