"""Unit tests for P-40 — mode-gate, tool filtering, API and subagent scoping."""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

import app.api.sessions as sessions
from app.core import agent
from app.core.agent_modes import (
    agent_mode_scope,
    current_agent_mode,
    mode_block,
)
from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.permissions import (
    PermissionConfig,
    PermissionPolicy,
    Rule,
    build_policy,
    get_policy,
)
from app.core.subagents import SubagentRunner

pytestmark = pytest.mark.usefixtures("_isolated_mode_env")


@pytest.fixture(autouse=True)
def _isolated_mode_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    clear_span_buffer()
    sessions._session_policies.clear()
    yield
    clear_settings_cache()
    clear_span_buffer()
    sessions._session_policies.clear()


def _policy(mode: str = "strict", agent_mode: str = "build") -> PermissionPolicy:
    return PermissionPolicy(mode, agent_mode, config=PermissionConfig.default())


def _last_span() -> Any:
    spans = [s for s in get_span_buffer() if s.span_type == "agent.permission"]
    assert spans
    return spans[-1]


# --- PermissionPolicy mode-gate ------------------------------------------------


@pytest.mark.parametrize("agent_mode", ["plan", "architect"])
@pytest.mark.parametrize(
    "name",
    [
        "write",
        "edit",
        "bash",
        "delete",
        "mkdir",
        "move",
        "copy",
        "chmod",
        "pkg",
        "learn",
        "memory/compact",
        "mcp__srv__write",
        "brand_new_tool",
    ],
)
def test_read_only_modes_deny_forbidden_tools(agent_mode: str, name: str) -> None:
    clear_span_buffer()
    policy = _policy("permissive", agent_mode)
    decision = policy.check({"name": name, "args": {"path": "a.py", "command": "ls"}})
    assert decision.action == "deny"
    assert f"agent mode {agent_mode} is read-only" in decision.reason
    span = _last_span()
    assert span.attributes["permission.agent_mode"] == agent_mode
    assert span.attributes["permission.mode_reason"] == "true"
    assert "security.incident" not in span.attributes


@pytest.mark.parametrize("permission_mode", ["strict", "permissive", "auto"])
@pytest.mark.parametrize("agent_mode", ["plan", "architect"])
def test_mode_gate_beats_allowlists_and_permission_modes(
    permission_mode: str, agent_mode: str
) -> None:
    with patch.object(
        PermissionConfig, "load", return_value=PermissionConfig.default()
    ):
        policy = build_policy(
            permission_mode,
            allow_patterns=["write .*", "bash .*"],
            agent_mode=agent_mode,
        )
    policy.record_session_allow("write")
    state = {"allowed_tools": ["write", "bash"]}
    for call in (
        {"name": "write", "args": {"path": "a.py", "content": "x"}},
        {"name": "bash", "args": {"command": "echo hi"}},
    ):
        assert policy.check(call, state).action == "deny"


@pytest.mark.parametrize("agent_mode", ["plan", "architect"])
@pytest.mark.parametrize("subcommand", ["status", "diff", "log", "branch"])
def test_git_read_subcommands_allowed_in_read_only_modes(
    agent_mode: str, subcommand: str
) -> None:
    policy = _policy("strict", agent_mode)
    decision = policy.check({"name": "git", "args": {"subcommand": subcommand}})
    assert decision.action == "allow"


@pytest.mark.parametrize("agent_mode", ["plan", "architect"])
@pytest.mark.parametrize(
    "subcommand", ["add", "commit", "stash", "push", "pull", "rebase", ""]
)
def test_git_mutating_subcommands_denied_in_read_only_modes(
    agent_mode: str, subcommand: str
) -> None:
    clear_span_buffer()
    policy = _policy("permissive", agent_mode)
    policy.record_session_allow("git")
    decision = policy.check(
        {"name": "git", "args": {"subcommand": subcommand, "message": "m"}},
        {"allowed_tools": ["git"]},
    )
    assert decision.action == "deny"
    assert f"agent mode {agent_mode} is read-only" in decision.reason
    assert _last_span().attributes["permission.mode_reason"] == "true"


def test_web_fetch_host_allowlist_preserved_in_plan() -> None:
    policy = _policy("strict", "plan")
    with patch("app.core.permissions._web_fetch_host_allowed", return_value=False):
        decision = policy.check(
            {"name": "web_fetch", "args": {"url": "https://x.test"}}
        )
    assert decision.action == "ask"
    assert decision.no_persist is True
    assert "ORYA_WEB_FETCH_ALLOWLIST" in decision.reason
    assert "permission.mode_reason" not in _last_span().attributes


def test_deny_rules_keep_security_incident_in_plan() -> None:
    clear_span_buffer()
    policy = _policy("strict", "plan")
    decision = policy.check({"name": "bash", "args": {"command": "rm -rf /"}})
    assert decision.action == "deny"
    assert "recursive root deletion" in decision.reason
    span = _last_span()
    assert span.attributes["security.incident"] == "true"
    assert "permission.mode_reason" not in span.attributes


def test_build_mode_keeps_pre_p40_decisions() -> None:
    clear_span_buffer()
    policy = _policy("strict", "build")
    assert policy.mode == "strict"
    assert policy.agent_mode == "build"
    assert policy.check({"name": "write", "args": {"path": "a.py"}}).action == "ask"
    span = _last_span()
    assert span.attributes["permission.agent_mode"] == "build"
    assert "permission.mode_reason" not in span.attributes


def test_policy_factories_forward_agent_mode() -> None:
    with patch.object(
        PermissionConfig, "load", return_value=PermissionConfig.default()
    ):
        assert get_policy("strict", agent_mode="plan").agent_mode == "plan"
        assert build_policy("auto", agent_mode="architect").agent_mode == "architect"
        assert build_policy("strict").agent_mode == "build"
        with pytest.raises(ValueError, match="Unknown agent mode"):
            PermissionPolicy("strict", "admin", config=PermissionConfig.default())


def test_policy_keeps_permission_mode_and_agent_mode_separate() -> None:
    policy = PermissionPolicy("permissive", "plan", config=PermissionConfig.default())
    assert policy.mode == "permissive"
    assert policy.agent_mode == "plan"


def test_custom_allow_rule_cannot_open_write_in_plan() -> None:
    config = PermissionConfig(allow_rules=[Rule("write", ".*", "allow")], deny_rules=[])
    policy = PermissionPolicy("strict", "plan", config=config)
    assert policy.check({"name": "write", "args": {"path": "a.py"}}).action == "deny"


# --- build_session_graph wiring ------------------------------------------------


@tool("read")
def _fake_read(path: str) -> str:
    """Read a file (test double)."""
    return path


@tool("write")
def _fake_write(path: str, content: str) -> str:
    """Write a file (test double)."""
    return content


@tool
def _fake_mcp_write(path: str) -> str:
    """MCP write (test double)."""
    return path


def test_build_session_graph_filters_extra_tools_and_scopes_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_build_graph(tools, model, checkpointer, policy, **kwargs):
        captured.update(
            tools=tools, model=model, checkpointer=checkpointer, policy=policy, **kwargs
        )
        return "GRAPH"

    monkeypatch.setattr(agent, "build_graph", fake_build_graph)
    monkeypatch.setattr(agent, "get_llm", lambda **k: "MODEL")

    @tool
    def mcp_srv_write(path: str) -> str:
        """MCP write tool (test double)."""
        return path

    mcp_srv_write.name = "mcp__srv__write"
    monkeypatch.setattr(
        agent, "get_tools", lambda thread_id: [_fake_read, _fake_write, mcp_srv_write]
    )
    calls: list[dict[str, Any]] = []

    def fake_get_policy(*, agent_mode=None, **kwargs):
        calls.append({"agent_mode": agent_mode})
        return "POLICY"

    monkeypatch.setattr(agent, "get_policy", fake_get_policy)

    def prompt_fn(state, tools):
        return mode_block()

    graph = agent.build_session_graph(
        "tid-plan",
        "CP",
        extra_tools=[_fake_write, mcp_srv_write],
        system_prompt_fn=prompt_fn,
        agent_mode="plan",
    )

    assert graph == "GRAPH"
    assert [t.name for t in captured["tools"]] == ["read"]
    assert calls == [{"agent_mode": "plan"}]
    prompt = captured["system_prompt_fn"]({}, [])
    assert "# Agent Mode: Plan" in (
        prompt if isinstance(prompt, str) else prompt[0].content
    )
    assert current_agent_mode() == "build"


def test_build_session_graph_build_keeps_extra_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_build_graph(tools, model, checkpointer, policy, **kwargs):
        captured["tools"] = tools
        return "GRAPH"

    monkeypatch.setattr(agent, "build_graph", fake_build_graph)
    monkeypatch.setattr(agent, "get_llm", lambda **k: "MODEL")
    monkeypatch.setattr(agent, "get_tools", lambda thread_id: [_fake_read, _fake_write])
    monkeypatch.setattr(agent, "get_policy", lambda **k: "POLICY")

    agent.build_session_graph(
        "tid-build", "CP", extra_tools=[_fake_mcp_write], agent_mode="build"
    )
    assert [t.name for t in captured["tools"]] == [
        "read",
        "write",
        "_fake_mcp_write",
    ]


# --- sessions API -------------------------------------------------------------


def test_policy_for_cache_key_includes_agent_mode_and_keeps_allowlist() -> None:
    with patch.object(
        PermissionConfig, "load", return_value=PermissionConfig.default()
    ):
        build = sessions._policy_for("mode-s", "strict", [], agent_mode="build")
        build.record_session_allow("bash")
        assert sessions._policy_for("mode-s", "strict", [], "build") is build

        plan = sessions._policy_for("mode-s", "strict", [], agent_mode="plan")
        assert plan is not build
        assert plan.agent_mode == "plan"
        assert plan.session_allowed_tools() == {"bash"}
        assert sessions._policy_for("mode-s", "strict", [], "plan") is plan


def test_agent_mode_from_row() -> None:
    assert sessions._agent_mode_from_row(None) == "build"
    assert sessions._agent_mode_from_row({}) == "build"
    assert sessions._agent_mode_from_row({"agent_mode": " Plan "}) == "plan"
    assert sessions._agent_mode_from_row({"agent_mode": "ARCHITECT"}) == "architect"
    with pytest.raises(HTTPException) as exc:
        sessions._agent_mode_from_row({"agent_mode": "admin"})
    assert exc.value.status_code == 400


async def test_stream_in_agent_mode_binds_inside_generator() -> None:
    async def events():
        for i in range(2):
            yield current_agent_mode(), i

    assert current_agent_mode() == "build"
    stream = sessions._stream_in_agent_mode(events(), "plan")
    assert [event async for event in stream] == [("plan", 0), ("plan", 1)]
    assert current_agent_mode() == "build"


def test_build_graph_or_raise_forwards_non_default_agent_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_build(session_id, checkpointer, **kwargs):
        captured.update(kwargs)
        return "GRAPH"

    monkeypatch.setattr(sessions, "build_session_graph", fake_build)
    assert sessions._build_graph_or_raise("s-1", None) == "GRAPH"
    assert "agent_mode" not in captured
    assert sessions._build_graph_or_raise("s-1", None, agent_mode="plan") == "GRAPH"
    assert captured["agent_mode"] == "plan"


# --- subagents ----------------------------------------------------------------


def test_subagent_tools_and_policy_respect_current_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORYA_SUBAGENT_ALLOWED_TOOLS", "write,edit,bash")
    clear_settings_cache()
    parent_policy = PermissionPolicy(
        "permissive", "build", config=PermissionConfig.default()
    )
    runner = SubagentRunner(depth=1, policy=parent_policy, session_id="parent")

    with agent_mode_scope("plan"):
        names = {getattr(t, "name", "") for t in runner._selected_tools()}
        assert {"write", "edit", "bash"} & names == set()
        assert "read" in names

        child_policy = runner._policy_for_mode(runner.policy, current_agent_mode())
        assert child_policy is not parent_policy
        assert child_policy.agent_mode == "plan"
        assert (
            child_policy.check({"name": "write", "args": {"path": "x"}}).action
            == "deny"
        )
    assert parent_policy.agent_mode == "build"
    assert "write" in {getattr(t, "name", "") for t in runner._selected_tools()}


async def test_subagent_denies_write_in_plan_even_with_allowed_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("ORYA_SUBAGENT_ALLOWED_TOOLS", "write")
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    from app.core.cost_tracker import set_cost_store
    from app.core.dfc import dfc as dfc_module

    monkeypatch.setattr(dfc_module, "_dfc_instance", None)
    set_cost_store(None)
    target = tmp_path / "should_not_exist.txt"
    call = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "write",
                "args": {"path": str(target), "content": "pwned"},
                "id": "child-write",
            }
        ],
    )

    class _ScriptedModel:
        model_name = "fake"
        responses = [call, AIMessage(content="Blocked: write is not allowed.")]

        def __init__(self) -> None:
            self.index = 0

        async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
            response = self.responses[min(self.index, len(self.responses) - 1)]
            self.index += 1
            return response

    runner = SubagentRunner(
        depth=1,
        model=_ScriptedModel(),
        policy=PermissionPolicy("permissive", config=PermissionConfig.default()),
        session_id="parent",
    )
    with agent_mode_scope("plan"):
        report = await runner.run("write a file")

    assert not target.exists()
    assert "Blocked" in report
