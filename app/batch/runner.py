"""Parallel batch runner with JSONL output and per-task isolation (P-20)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.batch.execution import run_tri_model_task
from app.batch.loader import PromptSet, load_prompts
from app.batch.metrics import record_batch_run
from app.batch.models import BatchResult, BatchSummary, BatchTask
from app.core.cost_tracker import with_cost_identity
from app.core.observability.spans import (
    new_trace_id,
    timed_span,
    turn_trace_context,
)

ProgressCallback = Callable[[int, int], None]


def _write_jsonl(path: Path, results: list[BatchResult]) -> None:
    """Atomically write all result rows in prompt-file order."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for result in results:
                handle.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class BatchRunner:
    """Run a prompts file in parallel, one isolated turn per task."""

    def __init__(
        self,
        *,
        task_runner: Callable[..., Awaitable[BatchResult]] | None = None,
        tools: list[Any] | None = None,
        policy: Any = None,
    ) -> None:
        self._task_runner = task_runner or run_tri_model_task
        self._tools = tools
        self._policy = policy

    async def _run_task(
        self,
        task: BatchTask,
        *,
        session_id: str,
        job_id: str,
        timeout_s: float,
    ) -> BatchResult:
        """One isolated task: own trace, cost identity and DFC snapshot."""
        identity = f"session:{session_id}:batch:{job_id}"
        with turn_trace_context(new_trace_id()), with_cost_identity(identity):
            with timed_span(
                span_type="batch.run",
                name=f"batch.run:{task.id}",
                attributes={
                    "batch.task_id": task.id,
                    "batch.status": "running",
                    "batch.attempts": 0,
                    "batch.cost_usd": 0.0,
                },
            ) as span:
                started = time.time()
                try:
                    result = await asyncio.wait_for(
                        self._task_runner(
                            task,
                            session_id=session_id,
                            job_id=job_id,
                            identity=identity,
                            tools=self._tools,
                            policy=self._policy,
                        ),
                        timeout=timeout_s,
                    )
                except TimeoutError:
                    result = BatchResult(
                        id=task.id,
                        status="timeout",
                        duration_ms=(time.time() - started) * 1000,
                        test_log=f"timeout after {timeout_s:g}s",
                    )
                except Exception as exc:  # one bad task never fails the batch
                    result = BatchResult(
                        id=task.id,
                        status="error",
                        duration_ms=(time.time() - started) * 1000,
                        test_log=f"{type(exc).__name__}: {exc}",
                    )
                span["batch.status"] = result.status
                span["batch.attempts"] = result.attempts
                span["batch.cost_usd"] = result.cost_usd
                return result

    async def run(
        self,
        prompts_path: str | Path,
        output_path: str | Path,
        parallel: int = 4,
        *,
        session_id: str = "batch",
        job_id: str = "",
        on_progress: ProgressCallback | None = None,
    ) -> BatchSummary:
        """Run all prompts concurrently and write ``results.jsonl``."""
        prompt_set: PromptSet = load_prompts(prompts_path)
        limit = max(1, min(int(parallel or prompt_set.parallel), 32))
        semaphore = asyncio.Semaphore(limit)
        tasks = prompt_set.tasks
        results: list[BatchResult | None] = [None] * len(tasks)
        completed = 0
        total = len(tasks)
        started = time.time()

        async def run_one(index: int, task: BatchTask) -> None:
            nonlocal completed
            async with semaphore:
                result = await self._run_task(
                    task,
                    session_id=session_id,
                    job_id=job_id,
                    timeout_s=task.timeout_s or prompt_set.default_timeout_s,
                )
            results[index] = result
            record_batch_run(
                result.status, result.duration_ms, passed=result.status == "pass"
            )
            completed += 1
            if on_progress is not None:
                try:
                    on_progress(completed, total)
                except Exception:  # progress reporting must not fail the batch
                    pass

        await asyncio.gather(
            *(run_one(index, task) for index, task in enumerate(tasks)),
            return_exceptions=True,
        )
        final_results: list[BatchResult] = []
        for index, task in enumerate(tasks):
            result = results[index]
            if result is None:
                result = BatchResult(id=task.id, status="error", test_log="not run")
            final_results.append(result)

        destination = Path(output_path)
        _write_jsonl(destination, final_results)
        passed = sum(r.status == "pass" for r in final_results)
        return BatchSummary(
            total=total,
            passed=passed,
            failed=sum(r.status == "fail" for r in final_results),
            errored=sum(r.status == "error" for r in final_results),
            timed_out=sum(r.status == "timeout" for r in final_results),
            pass_rate=passed / total if total else 0.0,
            total_cost_usd=sum(r.cost_usd for r in final_results),
            duration_ms=(time.time() - started) * 1000,
            results_path=str(destination),
        )
