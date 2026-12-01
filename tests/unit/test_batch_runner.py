"""Unit tests for the parallel P-20 batch runner."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.batch.metrics import get_batch_stats, reset_batch_stats
from app.batch.models import BatchResult, BatchTask
from app.batch.runner import BatchRunner
from app.core.observability.spans import (
    clear_span_buffer,
    current_turn_trace_id,
    get_span_buffer,
)


@pytest.fixture(autouse=True)
def _reset() -> None:
    clear_span_buffer()
    reset_batch_stats()
    yield
    clear_span_buffer()
    reset_batch_stats()


def _prompts(path: Path, count: int, *, timeout: float | None = None) -> Path:
    tasks: list[dict[str, Any]] = []
    for index in range(count):
        task: dict[str, Any] = {
            "id": f"task-{index:02d}",
            "prompt": f"prompt {index}",
            "criteria": ["criterion"],
        }
        if timeout is not None:
            task["timeout_s"] = timeout
        tasks.append(task)
    path.write_text(
        yaml.safe_dump(
            {
                "metadata": {"name": "test", "parallel": 4, "default_timeout_s": 5},
                "tasks": tasks,
            }
        ),
        encoding="utf-8",
    )
    return path


async def test_runner_limits_parallelism_and_writes_ordered_jsonl(
    tmp_path: Path,
) -> None:
    prompts = _prompts(tmp_path / "prompts.yml", 20)
    output = tmp_path / "results.jsonl"
    active = 0
    max_active = 0

    async def fake_runner(task: BatchTask, **kwargs: Any) -> BatchResult:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        return BatchResult(id=task.id, status="pass", cost_usd=0.01, attempts=1)

    summary = await BatchRunner(task_runner=fake_runner).run(
        prompts, output, parallel=4, session_id="test"
    )

    assert max_active <= 4
    rows = [
        json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 20
    assert [row["id"] for row in rows] == [f"task-{i:02d}" for i in range(20)]
    assert set(rows[0]) == {
        "id",
        "status",
        "duration_ms",
        "tokens",
        "cost_usd",
        "attempts",
        "diff",
        "test_log",
    }
    assert summary.total == 20 and summary.passed == 20
    assert summary.pass_rate == 1.0
    assert get_batch_stats()["runs"]["pass"] == 20


async def test_bad_task_and_timeout_do_not_fail_the_batch(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts.yml"
    prompts.write_text(
        yaml.safe_dump(
            {
                "metadata": {"parallel": 3, "default_timeout_s": 5},
                "tasks": [
                    {"id": "ok", "prompt": "ok"},
                    {"id": "boom", "prompt": "raises"},
                    {"id": "slow", "prompt": "sleeps", "timeout_s": 0.01},
                ],
            }
        ),
        encoding="utf-8",
    )

    async def fake_runner(task: BatchTask, **kwargs: Any) -> BatchResult:
        if task.id == "boom":
            raise RuntimeError("boom")
        if task.id == "slow":
            await asyncio.sleep(0.5)
        return BatchResult(id=task.id, status="pass")

    summary = await BatchRunner(task_runner=fake_runner).run(
        prompts, tmp_path / "results.jsonl", parallel=3
    )

    statuses = {
        row["id"]: row["status"]
        for row in (
            json.loads(line)
            for line in (tmp_path / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    }
    assert statuses == {"ok": "pass", "boom": "error", "slow": "timeout"}
    assert summary.passed == 1 and summary.failed == 0
    assert summary.errored == 1 and summary.timed_out == 1
    assert get_batch_stats()["runs"]["timeout"] == 1


async def test_spans_are_isolated_per_task_and_carry_batch_attributes(
    tmp_path: Path,
) -> None:
    prompts = _prompts(tmp_path / "prompts.yml", 10)
    traces: list[str | None] = []

    async def fake_runner(task: BatchTask, **kwargs: Any) -> BatchResult:
        traces.append(current_turn_trace_id())
        await asyncio.sleep(0.01)
        return BatchResult(id=task.id, status="pass", cost_usd=0.02, attempts=2)

    await BatchRunner(task_runner=fake_runner).run(
        prompts, tmp_path / "results.jsonl", parallel=4
    )

    assert all(trace for trace in traces)
    assert len(set(traces)) == 10
    spans = [record for record in get_span_buffer() if record.span_type == "batch.run"]
    assert len(spans) == 10
    assert all(span.attributes["batch.status"] == "pass" for span in spans)
    assert all(span.attributes["batch.attempts"] == 2 for span in spans)
    assert all(span.attributes["batch.cost_usd"] == 0.02 for span in spans)
    assert {span.attributes["batch.task_id"] for span in spans} == {
        f"task-{i:02d}" for i in range(10)
    }
