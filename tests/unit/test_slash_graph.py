"""Unit tests for P-38 — one-shot tool_choice on the planner's first hop."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from app.core.graph import build_graph, default_run_config


@tool
def echo(text: str) -> str:
    """Echo text back (tool_choice test)."""
    return f"echo:{text}"


class _BoundModel:
    def __init__(self, responses: list[AIMessage]) -> None:
        self.responses = list(responses)
        self.calls = 0

    async def ainvoke(self, messages: Any) -> AIMessage:
        self.calls += 1
        return self.responses[min(self.calls - 1, len(self.responses) - 1)]


class _Binder:
    def __init__(
        self,
        restricted_responses: list[AIMessage],
        normal_responses: list[AIMessage] | None = None,
    ) -> None:
        self.bind_kwargs: list[dict[str, Any]] = []
        self.normal = _BoundModel(normal_responses or restricted_responses)
        self.restricted = _BoundModel(restricted_responses)

    def bind_tools(self, tools: Any, **kwargs: Any) -> _BoundModel:
        self.bind_kwargs.append(kwargs)
        return self.restricted if kwargs.get("tool_choice") else self.normal


async def test_tool_choice_is_bound_only_for_the_first_call() -> None:
    tool_call = AIMessage(
        content="",
        tool_calls=[{"name": "echo", "args": {"text": "hi"}, "id": "call_1"}],
    )
    model = _Binder([tool_call], [AIMessage(content="final")])
    graph = build_graph([echo], model, None, None, tool_choice="none")

    result = await graph.ainvoke(
        {"messages": [HumanMessage("plan")]}, default_run_config("slash-1")
    )

    assert {"tool_choice": "none"} in model.bind_kwargs
    assert {} in model.bind_kwargs
    assert model.restricted.calls == 1
    assert model.normal.calls == 1
    assert result["messages"][-1].content == "final"


async def test_unrestricted_graph_never_binds_tool_choice() -> None:
    model = _Binder([AIMessage(content="final")])
    graph = build_graph([echo], model, None, None)
    await graph.ainvoke(
        {"messages": [HumanMessage("hi")]}, default_run_config("slash-2")
    )
    assert model.bind_kwargs == [{}]
    assert model.normal.calls == 1
    assert model.restricted.calls == 0


async def test_rejected_tool_choice_degrades_to_unrestricted_binding() -> None:
    class _RejectingBinder(_Binder):
        def bind_tools(self, tools: Any, **kwargs: Any) -> _BoundModel:
            self.bind_kwargs.append(kwargs)
            if kwargs:
                raise TypeError("unsupported tool_choice")
            return self.normal

    model = _RejectingBinder([AIMessage(content="final")])
    graph = build_graph([echo], model, None, None, tool_choice="none")
    result = await graph.ainvoke(
        {"messages": [HumanMessage("hi")]}, default_run_config("slash-3")
    )
    assert result["messages"][-1].content == "final"
    assert model.normal.calls == 1
