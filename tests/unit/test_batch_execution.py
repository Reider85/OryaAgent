"""Unit test for the tri-model task adapter used by the batch runner."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.batch.execution import run_tri_model_task
from app.batch.models import BatchTask


class FakePipeline:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.call: dict[str, Any] = {}

    async def execute_turn(self, *args: Any, **kwargs: Any) -> Any:
        self.call = {"args": args, "kwargs": kwargs}
        return SimpleNamespace(
            verdict=SimpleNamespace(verdict="pass", message="ok"),
            tokens={"executor": {"input": 10, "output": 20}},
            cost_usd=0.012,
            attempts=2,
            diff="diff text",
            test_log="tool log",
        )


async def test_task_adapter_maps_turn_result_and_keeps_dfc_isolated() -> None:
    created: list[FakePipeline] = []

    def factory(**kwargs: Any) -> FakePipeline:
        pipeline = FakePipeline(**kwargs)
        created.append(pipeline)
        return pipeline

    marker = object()
    task = BatchTask(
        id="a",
        prompt="do it",
        criteria=["criterion"],
        expected="expected output",
        tier="large",
    )

    result = await run_tri_model_task(
        task,
        session_id="s1",
        job_id="j1",
        dfc=marker,
        tools=[],
        pipeline_factory=factory,
    )

    assert result.status == "pass"
    assert result.tokens == {"executor": {"input": 10, "output": 20}}
    assert result.cost_usd == 0.012
    assert result.attempts == 2
    assert result.diff == "diff text"
    assert result.test_log == "ok\ntool log"
    assert created[0].kwargs["dfc"] is marker
    assert created[0].kwargs["identity"] == "session:s1:batch:j1"
    context = created[0].call["args"][3]
    assert context["criteria"] == ["criterion"]
    assert context["expected"] == "expected output"
