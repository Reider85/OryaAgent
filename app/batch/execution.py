"""Run one benchmark task through the completed B-25 pipeline (P-20)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from app.batch.models import BatchResult, BatchTask
from app.core.workflow.tri_model import TriModelPipeline, resolve_batch_model

PipelineFactory = Callable[..., Any]


def _default_pipeline_factory(
    *,
    dfc: Any,
    identity: str,
    session_id: str,
    tools: list[Any] | None,
    policy: Any,
) -> TriModelPipeline:
    """Build a fresh, tier-routed pipeline with sandbox permissions."""
    from app.core.permissions import PermissionPolicy
    from app.core.tools import get_tools

    return TriModelPipeline(
        dfc=dfc,
        identity=identity,
        model_resolver=resolve_batch_model,
        tools=tools if tools is not None else get_tools(session_id),
        policy=policy if policy is not None else PermissionPolicy(mode="auto"),
    )


async def run_tri_model_task(
    task: BatchTask,
    *,
    session_id: str = "batch",
    job_id: str = "",
    identity: str | None = None,
    dfc: Any = None,
    pipeline_factory: PipelineFactory | None = None,
    tools: list[Any] | None = None,
    policy: Any = None,
) -> BatchResult:
    """Execute one task with isolated DFC state and return its result row."""
    from app.core.dfc import DFC

    started = time.time()
    batch_identity = identity or f"session:{session_id}:batch:{job_id}"
    # A fresh DFC per task: no HOT/WARM/HEAT state leaks between prompts.
    task_dfc = dfc if dfc is not None else DFC()
    factory = pipeline_factory or _default_pipeline_factory
    pipeline = factory(
        dfc=task_dfc,
        identity=batch_identity,
        session_id=session_id,
        tools=tools,
        policy=policy,
    )
    effective_tools = tools if tools is not None else getattr(pipeline, "tools", [])
    turn = await pipeline.execute_turn(
        {"session_id": session_id, "task": task.prompt},
        effective_tools,
        task.prompt,
        {
            "criteria": task.criteria,
            "expected": task.expected,
            "tier": task.tier,
            "batch_id": task.id,
        },
    )
    status = "pass" if turn.verdict.verdict == "pass" else "fail"
    test_log = "\n".join(part for part in (turn.verdict.message, turn.test_log) if part)
    return BatchResult(
        id=task.id,
        status=status,
        duration_ms=(time.time() - started) * 1000,
        tokens=turn.tokens,
        cost_usd=turn.cost_usd,
        attempts=turn.attempts,
        diff=turn.diff,
        test_log=test_log,
    )
