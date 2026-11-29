"""Shadow-traffic dual prompt-version runs (P-11).

While the kill-switch ``ORYA_SHADOW_TRAFFIC_ENABLED`` is on, every turn also
runs the *other* A/B variant (P-07) through a second, isolated graph. The
primary reply is returned to the client unchanged; the shadow run only writes
an append-only JSONL event (the ``search_events`` analog of the spec), a
``shadow.call`` span and process-local Prometheus counters.

PROD priority postulate: shadow execution never shares mutable state with the
turn (own thread id, no checkpointer, no cost identity, own trace), never
executes tools (a deny-all ``PolicyLike``) and never raises into the request —
every failure becomes ``shadow.degraded=true`` plus a counter.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections import Counter
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import SystemMessage

from app.core.agent import build_session_graph, run_turn
from app.core.config import get_settings
from app.core.cost_tracker import price_usd, set_cost_identity
from app.core.experiments import Assignment, get_experiment
from app.core.graph import default_run_config
from app.core.llm.factory import get_llm
from app.core.observability.spans import emit_span, set_turn_trace
from app.core.prompt import build_system_prompt
from app.core.workspace import set_workspace

logger = logging.getLogger(__name__)

#: Upper size of the append-only event log before it is rotated once.
MAX_EVENT_LOG_BYTES = 10 * 1024 * 1024

#: Token assumption used for the pre-flight budget estimate (no network call).
ESTIMATED_INPUT_TOKENS = 6000
ESTIMATED_OUTPUT_TOKENS = 2000

_EVENT_LOCK = threading.Lock()
_PENDING_TASKS: set[asyncio.Task[Any]] = set()

_runs: Counter[tuple[str, str]] = Counter()
_degraded: Counter[str] = Counter()
_cost_usd: dict[str, float] = {}
_duration_sum_ms = 0.0
_duration_count = 0
_log_failures = 0


@dataclass(frozen=True)
class ShadowPlan:
    """Effective dual-run plan derived from the non-assigned P-07 variant."""

    turn_id: str
    experiment_id: str
    primary_variant: str
    shadow_variant: str
    prompt_version: str
    model: str | None
    provider: str | None
    estimated_cost_usd: float
    degraded_reason: str = ""


@dataclass(frozen=True)
class ShadowRequest:
    """Immutable snapshot handed to the detached shadow task."""

    turn_id: str
    session_id: str
    user_input: str
    assignment: Assignment
    primary_model: str | None
    primary_provider: str | None
    primary_prompt_version: str | None
    workspace: Path | None


@dataclass(frozen=True)
class _DenyDecision:
    """Minimal ``DecisionLike`` for the shadow-only deny-all policy."""

    action: str = "deny"
    reason: str = "shadow isolation"


class _ShadowDenyPolicy:
    """No tool in ``get_tools()`` may execute inside a shadow run.

    Implements the graph's ``PolicyLike`` protocol without going through
    :mod:`app.core.permissions` so shadow denials emit no permission audit
    spans and cannot mark a real incident.
    """

    def check(self, tool_call: dict[str, Any]) -> _DenyDecision:
        return _DenyDecision()

    def record_session_allow(self, tool_name: str) -> None:
        return None


def get_shadow_stats() -> dict[str, Any]:
    """Process-local counters consumed by the Prometheus renderer."""
    return {
        "runs": dict(_runs.items()),
        "degraded": dict(_degraded.items()),
        "cost_usd": dict(_cost_usd.items()),
        "duration_avg_ms": (
            _duration_sum_ms / _duration_count if _duration_count else 0.0
        ),
        "event_log_failures": _log_failures,
    }


def reset_shadow_stats() -> None:
    """Drop counters and tracked tasks (tests / explicit reset)."""
    _runs.clear()
    _degraded.clear()
    _cost_usd.clear()
    global _duration_sum_ms, _duration_count, _log_failures
    _duration_sum_ms = 0.0
    _duration_count = 0
    _log_failures = 0
    _PENDING_TASKS.clear()


def _count_run(variant: str, status: str) -> None:
    _runs[(variant, status)] += 1


def _note_degraded(reason: str) -> None:
    _degraded[reason] += 1


async def plan_shadow(
    assignment: Assignment,
    *,
    turn_id: str,
    primary_model: str | None = None,
) -> ShadowPlan | None:
    """Resolve the shadow arm, or ``None`` when there is nothing to compare.

    The first non-assigned variant of the P-07 experiment is deterministic —
    never ``random``. A pre-flight estimate via the shared pricing seam
    degrades over-budget runs before any network call is made.
    """
    try:
        experiment = await get_experiment(assignment.experiment_id)
    except Exception as exc:  # DB failure is a degrade, never an API error
        logger.warning("shadow experiment lookup degraded: %s", exc)
        _note_degraded("experiment_unavailable")
        return None
    if experiment is None:
        return None
    candidates = [
        variant
        for variant in experiment.variants
        if variant.name != assignment.variant_name
    ]
    if not candidates:
        return None
    shadow = candidates[0]
    if not (shadow.prompt_version or shadow.model or shadow.provider):
        return None
    model = shadow.model or primary_model or ""
    estimate = price_usd(model, ESTIMATED_INPUT_TOKENS, ESTIMATED_OUTPUT_TOKENS)
    cap = get_settings().shadow_max_cost_usd
    return ShadowPlan(
        turn_id=turn_id,
        experiment_id=assignment.experiment_id,
        primary_variant=assignment.variant_name,
        shadow_variant=shadow.name,
        prompt_version=shadow.prompt_version or "",
        model=shadow.model,
        provider=shadow.provider,
        estimated_cost_usd=estimate,
        degraded_reason="over_budget" if estimate > cap else "",
    )


def _events_path() -> Path:
    return get_settings().memory_dir / "shadow_events.jsonl"


def _append_events(records: list[dict[str, Any]]) -> None:
    """Append one JSON object per line under a process-wide lock."""
    global _log_failures
    path = _events_path()
    payload = "".join(
        json.dumps(record, sort_keys=True, default=str) + "\n" for record in records
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        if os.name == "nt":
            flags |= os.O_BINARY
        with _EVENT_LOCK:
            if path.exists() and path.stat().st_size > MAX_EVENT_LOG_BYTES:
                path.replace(path.with_name(path.name + ".1"))
            fd = os.open(path, flags, 0o600)
            try:
                os.write(fd, payload.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
    except Exception as exc:
        _log_failures += 1
        logger.warning("shadow event log skipped: %s", exc)


def _session_hash(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]


def _base_event(
    plan: ShadowPlan, session_id: str, role: str, timestamp: str
) -> dict[str, Any]:
    return {
        "ts": timestamp,
        "turn_id": plan.turn_id,
        "session_hash": _session_hash(session_id),
        "role": role,
        "experiment_id": plan.experiment_id,
        "primary_variant": plan.primary_variant,
        "shadow_variant": plan.shadow_variant,
        "prompt_version": plan.prompt_version,
    }


def _shadow_prompt_fn(version: str):
    """Same injected seam as P-07, with the shadow version marker."""

    def build(state: Any, tools: Any) -> list[Any]:
        return [
            *build_system_prompt(state, tools),
            SystemMessage(content=f"Experiment prompt version: {version}"),
        ]

    return build


async def _run_shadow(request: ShadowRequest) -> None:
    """Plan, run and log one shadow turn — all exceptions are swallowed."""
    plan = await plan_shadow(
        request.assignment,
        turn_id=request.turn_id,
        primary_model=request.primary_model,
    )
    if plan is None:
        return
    started = time.time()
    timestamp = datetime.now(UTC).isoformat()
    status = "ok"
    model = plan.model or request.primary_model or ""
    duration_ms = 0.0
    try:
        if plan.degraded_reason:
            status = "degraded"
            _note_degraded(plan.degraded_reason)
        else:
            llm = get_llm(
                provider=plan.provider or request.primary_provider,
                model=plan.model or request.primary_model,
                trace=False,
            )
            graph = build_session_graph(
                f"shadow:{request.turn_id}",
                None,
                model=llm,
                policy=_ShadowDenyPolicy(),
                system_prompt_fn=_shadow_prompt_fn(plan.prompt_version),
            )
            result = await run_turn(
                graph,
                request.user_input,
                default_run_config(f"shadow:{request.turn_id}"),
            )
            status = result.status
    except Exception as exc:
        status = "error"
        _note_degraded("run_failed")
        logger.warning("shadow run degraded (turn=%s): %s", request.turn_id, exc)
    finally:
        duration_ms = (time.time() - started) * 1000
        global _duration_sum_ms, _duration_count
        _duration_sum_ms += duration_ms
        _duration_count += 1
        _cost_usd[plan.shadow_variant] = (
            _cost_usd.get(plan.shadow_variant, 0.0) + plan.estimated_cost_usd
        )
        _count_run(plan.shadow_variant, status)
        emit_span(
            span_type="shadow.call",
            name=f"shadow.call:{plan.shadow_variant}",
            attributes={
                "shadow.turn_id": plan.turn_id,
                "shadow.variant": plan.shadow_variant,
                "shadow.primary_variant": plan.primary_variant,
                "shadow.prompt_version": plan.prompt_version,
                "shadow.model": model,
                "shadow.status": status,
                "shadow.degraded": "true" if status != "ok" else "false",
                "shadow.reason": plan.degraded_reason,
                "shadow.duration_ms": round(duration_ms, 3),
                "shadow.estimated_cost_usd": plan.estimated_cost_usd,
            },
            status=status,
            model=model,
        )
        event = _base_event(plan, request.session_id, "shadow", timestamp)
        event.update(
            {
                "status": status,
                "duration_ms": round(duration_ms, 3),
                "cost_usd": plan.estimated_cost_usd,
                "degraded": status != "ok",
                "reason": plan.degraded_reason,
            }
        )
        _append_events([event])


def _launch_shadow(request: ShadowRequest) -> None:
    """Bind the isolated context and start the detached task."""
    set_turn_trace(secrets.token_hex(16))
    set_cost_identity(None)
    set_workspace(request.workspace)
    task = asyncio.create_task(_run_shadow(request))
    _PENDING_TASKS.add(task)
    task.add_done_callback(_PENDING_TASKS.discard)


def schedule_shadow(
    *,
    session_id: str,
    user_input: str,
    assignment: Assignment | None,
    primary_model: str | None = None,
    primary_provider: str | None = None,
    prompt_version: str | None = None,
    workspace: Path | None = None,
) -> str | None:
    """Start a detached shadow run; return its turn id for event correlation.

    The kill-switch is checked synchronously so a disabled deployment never
    creates a task. The response path never awaits the shadow — it only gets
    the cheap correlation id back.
    """
    if not get_settings().shadow_traffic_enabled or assignment is None:
        return None
    request = ShadowRequest(
        turn_id=secrets.token_hex(8),
        session_id=session_id,
        user_input=user_input,
        assignment=assignment,
        primary_model=primary_model,
        primary_provider=primary_provider,
        primary_prompt_version=prompt_version,
        workspace=workspace,
    )
    try:
        copy_context().run(_launch_shadow, request)
    except Exception as exc:
        _note_degraded("schedule_failed")
        logger.warning("shadow scheduling skipped: %s", exc)
        return None
    return request.turn_id


def record_primary_event(
    turn_id: str | None,
    *,
    session_id: str,
    experiment_id: str,
    variant: str,
    prompt_version: str | None = None,
    model: str | None = None,
    status: str = "ok",
    duration_ms: float = 0.0,
    cost_usd: float = 0.0,
) -> None:
    """Append the primary half of a dual run (never affects the reply)."""
    if turn_id is None:
        return
    timestamp = datetime.now(UTC).isoformat()
    plan = ShadowPlan(
        turn_id=turn_id,
        experiment_id=experiment_id,
        primary_variant=variant,
        shadow_variant="",
        prompt_version=prompt_version or "",
        model=model,
        provider=None,
        estimated_cost_usd=cost_usd,
    )
    event = _base_event(plan, session_id, "primary", timestamp)
    event.update(
        {
            "status": status,
            "duration_ms": round(duration_ms, 3),
            "cost_usd": cost_usd,
            "degraded": False,
            "reason": "",
        }
    )
    _append_events([event])
