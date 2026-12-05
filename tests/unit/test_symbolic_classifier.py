"""Unit tests for P-21 — symbolic shortcut and LLM bypass."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.api.metrics import _render_symbolic_metrics
from app.core.config import clear_settings_cache, get_settings
from app.core.graph import build_graph
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.workflow.symbolic_classifier import (
    ALLOWED_SYMBOLIC_TOOLS,
    SYMBOLIC_PATTERNS,
    SymbolicClassifier,
    try_symbolic_shortcut,
)
from app.core.workflow.symbolic_metrics import (
    get_symbolic_stats,
    reset_symbolic_stats,
)
from app.core.workflow.tri_model import TriModelPipeline

_MANAGED_ENV_VARS = frozenset(
    {
        "SYMBOLIC_SHORTCUT_ENABLED",
        "SYMBOLIC_CLASSIFIER_MODEL",
        "SYMBOLIC_RENAME_MAX_FILES",
    }
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings and the process-local span/metric state."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_symbolic_stats()
    clear_span_buffer()
    yield
    clear_span_buffer()
    reset_symbolic_stats()
    clear_settings_cache()


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYMBOLIC_SHORTCUT_ENABLED", "true")
    clear_settings_cache()


class FakeTool:
    """Minimal LangChain-like tool exposing ``name``/``ainvoke``."""

    def __init__(self, name: str, result: Any = "ok", *, error: bool = False) -> None:
        self.name = name
        self.result = result
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, args: dict[str, Any]) -> Any:
        self.calls.append(args)
        if self.error:
            raise RuntimeError("lsp unavailable")
        return self.result


class FakePolicy:
    def __init__(self, allowed: set[str]) -> None:
        self.allowed = allowed

    def check(self, call: dict[str, Any]) -> str:
        return "allow" if call["name"] in self.allowed else "deny"

    def record_session_allow(self, tool_name: str) -> None:
        self.allowed.add(tool_name)


class FakeModel:
    """Chat model double: records calls, never auto-emits tool calls."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.messages: list[Any] = []

    async def ainvoke(self, messages: list[Any]) -> Any:
        self.messages.append(messages)
        index = min(len(self.messages) - 1, len(self.responses) - 1)
        return AIMessage(
            content=self.responses[index],
            usage_metadata={
                "input_tokens": 10,
                "output_tokens": 20,
                "total_tokens": 30,
            },
        )

    def bind_tools(self, tools: list[Any]) -> FakeModel:
        return self


PLAN_JSON = json.dumps(
    {
        "steps": ["do it"],
        "criteria": ["done"],
        "prefetch_hints": [],
        "tier": "large",
    }
)
PASS_JSON = json.dumps({"verdict": "pass", "message": "ok", "confidence": 1.0})
FAIL_JSON = json.dumps(
    {"verdict": "fail", "message": "diff mismatch", "confidence": 1.0}
)


def test_settings_defaults_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    assert settings.symbolic_shortcut_enabled is False
    assert settings.symbolic_classifier_model == "claude-haiku-3.5"
    assert settings.symbolic_rename_max_files == 100

    _enable(monkeypatch)
    monkeypatch.setenv("SYMBOLIC_RENAME_MAX_FILES", "7")
    clear_settings_cache()
    settings = get_settings()
    assert settings.symbolic_shortcut_enabled is True
    assert settings.symbolic_rename_max_files == 7


def test_classifier_regex_acceptance_criteria() -> None:
    classifier = SymbolicClassifier()
    assert classifier.classify("rename UserService to AccountService") == (
        "lsp.rename",
        {"old_name": "UserService", "new_name": "AccountService"},
    )
    assert classifier.classify("format src/main.py") == (
        "lsp.format",
        {"file_path": "src/main.py"},
    )
    assert classifier.classify("organize imports in src/utils.py") == (
        "lsp.organize_imports",
        {"file_path": "src/utils.py"},
    )
    assert classifier.classify("extract variable total from src/a.py") == (
        "lsp.extract_variable",
        {"name": "total", "file": "src/a.py"},
    )
    assert classifier.classify("refactor this code") == (None, None)


def test_pattern_table_drives_whitelist() -> None:
    assert len(SYMBOLIC_PATTERNS) == 4
    assert ALLOWED_SYMBOLIC_TOOLS == {row.tool for row in SYMBOLIC_PATTERNS}
    assert "lsp.rename" in ALLOWED_SYMBOLIC_TOOLS


async def test_llm_mini_fallback_and_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    classifier = SymbolicClassifier()
    llm = FakeModel(['{"tool": "lsp.format", "args": {"file": "a.py"}}'])
    assert await classifier.classify_async("tidy a.py please", llm=llm) == (
        "lsp.format",
        {"file": "a.py"},
    )
    bad = FakeModel(['{"tool": "bash", "args": {}}'])
    assert await classifier.classify_async("run something", llm=bad) == (None, None)


async def test_classify_disabled_without_kill_switch() -> None:
    classifier = SymbolicClassifier()
    assert classifier.classify("rename A to B")[0] == "lsp.rename"
    assert await classifier.classify_async("rename A to B") == (None, None)


async def test_direct_bypass_emits_span_and_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    tool = FakeTool("lsp_rename", "renamed")
    result = await try_symbolic_shortcut(
        "rename UserService to AccountService",
        tools=[tool],
        policy=FakePolicy({"lsp.rename"}),
        session_id="s1",
    )
    assert result is not None and result.tool == "lsp.rename"
    assert tool.calls[0] == {"old_name": "UserService", "new_name": "AccountService"}
    spans = [r for r in get_span_buffer() if r.span_type == "agent.symbolic_shortcut"]
    assert len(spans) == 1
    assert spans[0].attributes["bypass_executor"] == "true"
    assert spans[0].attributes["tool.name"] == "lsp.rename"
    assert json.loads(spans[0].attributes["tool.args"])["new_name"] == "AccountService"
    assert get_symbolic_stats()["shortcuts"] == 1


async def test_fallback_when_lsp_tool_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    result = await try_symbolic_shortcut(
        "format src/main.py", tools=[FakeTool("lsp_rename")]
    )
    assert result is None
    stats = get_symbolic_stats()
    assert stats["fallbacks"] == 1
    assert stats["usage"] == 0.0
    span = [r for r in get_span_buffer() if r.span_type == "agent.symbolic_shortcut"][0]
    assert span.attributes["bypass_executor"] == "false"
    assert span.attributes["fallback.reason"] == "tool_unavailable"


async def test_fallback_on_tool_error_and_denied_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    assert (
        await try_symbolic_shortcut(
            "rename A to B",
            tools=[FakeTool("lsp_rename", error=True)],
            policy=FakePolicy({"lsp.rename"}),
        )
        is None
    )
    assert (
        await try_symbolic_shortcut(
            "rename A to B",
            tools=[FakeTool("lsp_rename")],
            policy=FakePolicy(set()),
        )
        is None
    )
    assert get_symbolic_stats()["fallbacks"] == 2


async def test_rename_safety_requires_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    symbols = [
        {
            "name": "UserService",
            "location": {
                "uri": f"file:///tmp/f{i}.py",
                "range": {"start": {"line": i, "character": 0}},
            },
        }
        for i in range(101)
    ]
    search = FakeTool("lsp_symbol_search", {"symbols": symbols})
    rename = FakeTool("lsp_rename")
    result = await try_symbolic_shortcut(
        "rename UserService to AccountService", tools=[search, rename]
    )
    assert result is not None and result.needs_confirm is True
    assert rename.calls == []
    assert [r for r in get_span_buffer() if r.span_type == "agent.symbolic_shortcut"][
        0
    ].attributes["confirm.required"] == "true"


async def test_tri_model_bypasses_executor_then_falls_back_on_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    rename = FakeTool("lsp_rename", "renamed")
    executor = FakeModel(["executor did it"])
    pipeline = TriModelPipeline(
        planner=FakeModel([PLAN_JSON]),
        executor=executor,
        tester=FakeModel([FAIL_JSON, PASS_JSON]),
        tools=[rename],
        policy=FakePolicy({"lsp.rename"}),
        symbolic_classifier=SymbolicClassifier(),
    )
    result = await pipeline.execute_turn(
        {"session_id": "s1"}, [rename], "rename UserService to AccountService"
    )
    assert result.verdict.verdict == "pass"
    assert result.execution_result["message"] == "executor did it"
    assert len(executor.messages) == 1
    assert get_symbolic_stats()["fallbacks"] >= 1


async def test_tri_model_shortcut_passes_tester(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    rename = FakeTool("lsp_rename", "renamed")
    executor = FakeModel(["should not run"])
    pipeline = TriModelPipeline(
        planner=FakeModel([PLAN_JSON]),
        executor=executor,
        tester=FakeModel([PASS_JSON]),
        tools=[rename],
        policy=FakePolicy({"lsp.rename"}),
        symbolic_classifier=SymbolicClassifier(),
    )
    result = await pipeline.execute_turn(
        {"session_id": "s1"}, [rename], "rename UserService to AccountService"
    )
    assert result.verdict.verdict == "pass"
    assert result.symbolic_used is True
    assert executor.messages == []
    assert result.execution_result["tools_used"] == ["lsp.rename"]


async def test_interactive_graph_bypasses_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    rename = FakeTool("lsp_rename", "renamed")
    model = FakeModel(["should not run"])
    graph = build_graph(
        [rename], model, None, FakePolicy({"lsp.rename"}), session_id="s1"
    )
    config = {"configurable": {"thread_id": "t1"}}
    final = await graph.ainvoke(
        {"messages": [HumanMessage("rename UserService to AccountService")]}, config
    )
    messages = final["messages"]
    assert any(isinstance(m, ToolMessage) and "renamed" in m.content for m in messages)
    assert final.get("symbolic_used") is True
    assert model.messages == []
    assert any(
        isinstance(m, AIMessage) and "lsp.rename" in str(m.content) for m in messages
    )


async def test_interactive_graph_regular_turn_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    model = FakeModel(["regular answer"])
    graph = build_graph([], model, None, None)
    final = await graph.ainvoke(
        {"messages": [HumanMessage("refactor this code")]},
        {"configurable": {"thread_id": "t2"}},
    )
    assert not final.get("symbolic_used")
    assert len(model.messages) == 1
    assert isinstance(final["messages"][-1], AIMessage)


def test_prometheus_renderer_always_exposes_both_metrics() -> None:
    text = "\n".join(_render_symbolic_metrics())
    assert "# TYPE orya_symbolic_shortcut_usage gauge" in text
    assert "# TYPE orya_symbolic_shortcut_fallback_total counter" in text
    assert "orya_symbolic_shortcut_usage 0.0000" in text
