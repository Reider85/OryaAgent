"""Unit tests for P-38 — API wiring of slash presets, tier and tool choice."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from langchain_core.messages import HumanMessage, SystemMessage

import app.api.sessions as sessions
from app.api.sessions import MessageCreate, ResumeRequest
from app.core.llm.cost_router import ModelSelection


def test_request_models_accept_command_and_tier() -> None:
    message = MessageCreate(content="/plan build", command="/plan build", tier="small")
    resume = ResumeRequest(decision="allow", command="/plan build")
    assert message.command == "/plan build"
    assert message.tier == "small"
    assert resume.command == "/plan build"
    assert ResumeRequest(decision="allow").command is None


def test_prompt_wrapper_appends_preset_after_base() -> None:
    slash = sessions.get_slash_registry().resolve("/review foo.py")
    assert slash is not None

    def base(state, tools):
        return [SystemMessage(content="stable"), HumanMessage(content="user")]

    wrapped = sessions._slash_prompt_fn(base, slash)
    result = wrapped({}, [])
    assert isinstance(result[-1], SystemMessage)
    assert "## Slash command: /review" in result[-1].content
    assert result[0].content == "stable"

    text_wrapper = sessions._slash_prompt_fn(lambda state, tools: "stable", slash)
    text_result = text_wrapper({}, [])
    assert text_result[0].content == "stable"
    assert "Slash command" in text_result[-1].content


def test_resolve_command_records_audit_span(monkeypatch) -> None:
    spans: list[dict] = []
    monkeypatch.setattr(sessions, "emit_span", lambda **kwargs: spans.append(kwargs))

    async def fake_hook(*args, **kwargs):
        return None

    monkeypatch.setattr(sessions, "record_hook_execution", fake_hook)
    command = asyncio.run(sessions._resolve_slash_command("s-1", "/plan task"))
    assert command is not None
    assert command.tool_choice == "none"
    assert spans
    assert spans[0]["attributes"]["slash.name"] == "plan"


def test_resolve_turn_model_receives_tier(monkeypatch) -> None:
    captured: dict = {}

    async def fake_resolve(identity, model, provider, *, tier=None):
        captured["tier"] = tier
        return ModelSelection(model="m", tier=tier or "")

    async def fake_migration(*args, **kwargs):
        return SimpleNamespace(model=None, provider=None)

    monkeypatch.setattr(sessions, "resolve_turn_model", fake_resolve)
    monkeypatch.setattr(sessions, "resolve_migration", fake_migration)

    asyncio.run(
        sessions._resolve_turn_model_or_raise("identity", None, None, tier="small")
    )
    assert captured["tier"] == "small"


def test_graph_build_receives_tool_choice(monkeypatch) -> None:
    captured: dict = {}

    def fake_build(session_id, checkpointer, **kwargs):
        captured.update(kwargs)
        return "graph"

    monkeypatch.setattr(sessions, "build_session_graph", fake_build)
    graph = sessions._build_graph_or_raise("s-1", None, tool_choice="none")
    assert graph == "graph"
    assert captured["tool_choice"] == "none"
