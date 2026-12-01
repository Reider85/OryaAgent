"""Unit tests for the P-23 judge MCP server and client seam."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolRequest

from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.workflow.state import Plan
from app.mcp import judge_mcp
from app.mcp.judge_mcp import TOOL_NAME, JudgeConfig, JudgeMCPServer

PLAN = Plan(
    steps=["implement"],
    criteria=["tests pass"],
    prefetch_hints=[],
    tier="tournament",
)


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("ORYA_") or key.startswith("JUDGE_MCP_"):
            monkeypatch.delenv(key, raising=False)
    clear_settings_cache()
    clear_span_buffer()
    yield
    clear_settings_cache()
    clear_span_buffer()


class FakeModel:
    def __init__(self, content: str) -> None:
        self.content = content
        self.prompts: list[str] = []

    async def ainvoke(self, messages: Any) -> Any:
        last = messages[-1]
        self.prompts.append(str(last if isinstance(last, str) else last.content))
        return SimpleNamespace(
            content=self.content,
            usage_metadata={"input_tokens": 100, "output_tokens": 20},
        )


async def test_list_tools_exposes_select_winner() -> None:
    server = JudgeMCPServer(JudgeConfig(model="judge-alias"))
    result = await server.list_tools()
    assert [tool.name for tool in result.tools] == [TOOL_NAME]
    assert result.tools[0].inputSchema["required"] == [
        "plan",
        "criteria",
        "candidates",
    ]


async def test_call_tool_dispatches_and_unwraps_winner(monkeypatch: Any) -> None:
    async def fake_select(
        plan: Any, criteria: list[str], candidates: list[Any], **kwargs: Any
    ) -> int:
        assert criteria == ["tests pass"]
        assert len(candidates) == 2
        return 1

    monkeypatch.setattr(judge_mcp, "select_winner", fake_select)
    server = JudgeMCPServer(JudgeConfig())
    request = CallToolRequest(
        params={
            "name": TOOL_NAME,
            "arguments": {
                "plan": {},
                "criteria": ["tests pass"],
                "candidates": ["diff-a", "diff-b"],
            },
        }
    )
    result = await server.call_tool(request)
    assert result.isError is not True
    assert json.loads(result.content[0].text) == {"winner_idx": 1}


async def test_unknown_tool_returns_is_error() -> None:
    server = JudgeMCPServer(JudgeConfig())
    request = CallToolRequest(params={"name": "does.not.exist", "arguments": {}})
    result = await server.call_tool(request)
    assert result.isError is True


def test_http_facade_health_tools_and_call(monkeypatch: Any) -> None:
    async def fake_select(
        plan: Any, criteria: list[str], candidates: list[Any], **kwargs: Any
    ) -> int:
        return 0

    monkeypatch.setattr(judge_mcp, "select_winner", fake_select)
    client = TestClient(judge_mcp.create_http_app(JudgeConfig()))
    assert client.get("/health").json() == {"status": "ok"}
    tools = client.get("/tools").json()["tools"]
    assert tools[0]["name"] == TOOL_NAME
    response = client.post(
        "/call",
        json={
            "name": TOOL_NAME,
            "arguments": {
                "plan": {},
                "criteria": ["tests pass"],
                "candidates": ["diff-a"],
            },
        },
    )
    assert response.status_code == 200
    assert response.json() == {"content": [{"winner_idx": 0}]}


async def test_select_winner_emits_judge_call_span_and_clamps(monkeypatch: Any) -> None:
    fake = FakeModel(json.dumps({"winner_idx": 99}))
    monkeypatch.setattr(judge_mcp, "get_llm", lambda model: fake)
    winner = await judge_mcp.select_winner(
        PLAN, ["tests pass"], ["diff-a", "diff-b"], model="judge-alias"
    )
    assert winner == -1
    spans = [record for record in get_span_buffer() if record.span_type == "judge.call"]
    assert len(spans) == 1
    assert spans[0].attributes["judge.model"] == "judge-alias"
    assert spans[0].attributes["judge.cost"] >= 0.0
    assert spans[0].attributes["judge.candidates"] == 2
    assert "Criteria:" in fake.prompts[0]


async def test_select_winner_handles_malformed_model_output(monkeypatch: Any) -> None:
    fake = FakeModel("not json")
    monkeypatch.setattr(judge_mcp, "get_llm", lambda model: fake)
    winner = await judge_mcp.select_winner(PLAN, ["tests pass"], ["diff-a"])
    assert winner == -1


async def test_select_winner_via_mcp_uses_http_facade(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}

    class FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def post(self, path: str, *, json: Any, headers: Any) -> Any:
            captured["path"] = path
            captured["payload"] = json
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"content": [{"winner_idx": 1}]},
            )

    monkeypatch.setattr(judge_mcp.httpx, "AsyncClient", FakeAsyncClient)
    winner = await judge_mcp.select_winner_via_mcp(
        PLAN, ["tests pass"], ["diff-a", "diff-b"]
    )
    assert winner == 1
    assert captured["path"] == "/call"
    assert captured["payload"]["name"] == TOOL_NAME
    assert len(captured["payload"]["arguments"]["candidates"]) == 2
    assert any(record.span_type == "mcp.call" for record in get_span_buffer())
