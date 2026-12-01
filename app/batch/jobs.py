"""In-process registry for async P-20 batch jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

from app.batch.models import BatchJobState


class BatchJobRegistry:
    """Tracks job ids, progress and detached asyncio tasks."""

    def __init__(self) -> None:
        self._jobs: dict[str, BatchJobState] = {}
        self._tasks: set[asyncio.Task[Any]] = set()

    def create(self, job_id: str, total: int = 0) -> BatchJobState:
        """Register a new running job (caller mints the id)."""
        state = BatchJobState(job_id=job_id, status="running", total=total)
        self._jobs[job_id] = state
        return state

    def get(self, job_id: str) -> BatchJobState | None:
        """Return the job state or ``None``."""
        return self._jobs.get(job_id)

    def update(self, job_id: str, **fields: Any) -> BatchJobState | None:
        """Apply a partial state update (never raises for unknown ids)."""
        state = self._jobs.get(job_id)
        if state is None:
            return None
        for key, value in fields.items():
            if hasattr(state, key):
                setattr(state, key, value)
        return state

    def start(self, job_id: str, coroutine: Awaitable[Any]) -> None:
        """Schedule a job, keeping a strong reference until it finishes."""

        async def _run() -> None:
            try:
                await coroutine
            except asyncio.CancelledError:
                self.update(job_id, status="failed", error="cancelled")
            except Exception as exc:  # surface failures through status polling
                self.update(job_id, status="failed", error=str(exc))
            finally:
                state = self.get(job_id)
                if state is not None and state.status == "running":
                    self.update(job_id, status="completed")

        task = asyncio.create_task(_run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        """Cancel all live jobs (FastAPI lifespan teardown)."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()

    def reset(self) -> None:
        """Drop all state (tests)."""
        self._jobs.clear()
        self._tasks.clear()


_registry: BatchJobRegistry | None = None


def get_batch_jobs() -> BatchJobRegistry:
    """Process-wide registry singleton."""
    global _registry
    if _registry is None:
        _registry = BatchJobRegistry()
    return _registry
