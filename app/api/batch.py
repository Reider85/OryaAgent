"""Batch pipeline HTTP API (P-20).

The session id is an isolation label for cost/trace identity; no session row
is required. Long runs are detached jobs tracked in process state — the async
endpoint never awaits the benchmark.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.batch.jobs import get_batch_jobs
from app.batch.loader import load_prompts
from app.core.config import get_settings

router = APIRouter(tags=["batch"])


class BatchRunRequest(BaseModel):
    """Body shared by the sync and async run endpoints."""

    input: str = Field(default="prompts.yml", min_length=1)
    output: str | None = None
    parallel: int | None = Field(default=None, ge=1, le=32)


class BatchCompareRequest(BaseModel):
    """Two ``results.jsonl`` files to compare."""

    current: str = Field(min_length=1)
    baseline: str = Field(min_length=1)


def _require_enabled() -> None:
    """Fail fast when the P-20 kill-switch is off."""
    if not get_settings().batch_enabled:
        raise HTTPException(
            status_code=503,
            detail="batch pipeline disabled (set ORYA_BATCH_ENABLED=true)",
        )


def _safe_path(value: str) -> Path:
    """Resolve a caller-supplied path inside the allowlisted roots."""
    from app.tools._validators import validate_path

    try:
        return validate_path(value)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"invalid path: {exc}") from exc


def _output_path(value: str | None, job_id: str) -> Path:
    """Pick the JSONL destination for one job."""
    if value:
        return _safe_path(value)
    settings = get_settings()
    base = Path(settings.batch_output_dir).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{job_id}.jsonl"


@router.post("/sessions/{session_id}/batch/run")
async def run_batch_sync(session_id: str, request: BatchRunRequest) -> dict[str, Any]:
    """Run a whole benchmark file in-process with a 60-minute ceiling."""
    from app.batch.runner import BatchRunner

    _require_enabled()
    prompts = _safe_path(request.input)
    if not prompts.is_file():
        raise HTTPException(
            status_code=404, detail=f"prompts file not found: {prompts}"
        )
    output = _output_path(request.output, "sync")
    parallel = request.parallel or get_settings().batch_parallel
    try:
        summary = await asyncio.wait_for(
            BatchRunner().run(
                prompts,
                output,
                parallel,
                session_id=session_id,
                job_id="sync",
            ),
            timeout=get_settings().batch_timeout_s,
        )
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="batch run timed out") from exc
    return summary.to_dict()


@router.post("/sessions/{session_id}/batch/run/async")
async def run_batch_async(session_id: str, request: BatchRunRequest) -> dict[str, str]:
    """Start a detached batch job; return its id without awaiting the run."""
    from app.batch.runner import BatchRunner

    _require_enabled()
    prompts = _safe_path(request.input)
    if not prompts.is_file():
        raise HTTPException(
            status_code=404, detail=f"prompts file not found: {prompts}"
        )
    try:
        total = len(load_prompts(prompts).tasks)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job_id = uuid4().hex
    output = _output_path(request.output, job_id)
    parallel = request.parallel or get_settings().batch_parallel
    registry = get_batch_jobs()
    registry.create(job_id, total=total)

    async def _work() -> None:
        def progress(completed: int, count: int) -> None:
            registry.update(
                job_id,
                completed=completed,
                progress=round(completed / count * 100) if count else 100,
            )

        summary = await BatchRunner().run(
            prompts,
            output,
            parallel,
            session_id=session_id,
            job_id=job_id,
            on_progress=progress,
        )
        registry.update(
            job_id,
            status="completed",
            progress=100,
            result_path=summary.results_path,
        )

    registry.start(job_id, _work())
    return {"job_id": job_id}


@router.get("/batch/status/{job_id}")
async def batch_status(job_id: str) -> dict[str, Any]:
    """Poll progress of an async batch job."""
    state = get_batch_jobs().get(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"unknown batch job {job_id}")
    return state.to_dict()


@router.get("/batch/results/{job_id}")
async def batch_results(job_id: str) -> FileResponse:
    """Download the ``results.jsonl`` artifact of a finished job."""
    state = get_batch_jobs().get(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"unknown batch job {job_id}")
    if not state.result_path:
        raise HTTPException(status_code=409, detail="batch job has no results yet")
    path = Path(state.result_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="results file is missing")
    return FileResponse(path, media_type="application/json", filename="results.jsonl")


@router.post("/batch/compare")
async def compare_batches(request: BatchCompareRequest) -> dict[str, Any]:
    """Diff status, latency and cost between two benchmark runs."""
    from app.batch.comparator import BenchmarkComparator

    _require_enabled()
    try:
        report = BenchmarkComparator().compare(
            _safe_path(request.current), _safe_path(request.baseline)
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return report.to_dict()
