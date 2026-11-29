"""LLM-migration framework (P-10): sticky canary rollouts and session snapshots.

A migration is a rollout from one model/provider alias to another. Traffic is
split by a deterministic SHA-256 bucket of ``salt|migration_id|sticky_key``
(never ``random``), ramped through 1/5/25/50/100%. The first canary turn of a
session stores a snapshot of its original model/provider before switching, so
rollback restores every affected session to its own previous model.

Definitions resolve DB → ``ORYA_LLM_MIGRATION_CONFIG`` JSON → ``llm_migration:``
YAML → empty. All database work is best-effort: an unavailable database means
config-only definitions and in-process rollback state, never a failed turn.
The kill-switch ``ORYA_LLM_MIGRATION_ENABLED`` (default off) makes every hook a
no-op and leaves the v6 selection path unchanged.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from app.core.config import get_settings, llm_migration_block
from app.core.observability.spans import emit_span, set_pending_span_attributes

logger = logging.getLogger(__name__)

PHASES = (1, 5, 25, 50, 100)
STATUSES = ("prepared", "active", "rolled_back", "completed")
DEFAULT_MIN_SAMPLES = 50
DEFAULT_ERROR_RATE_DELTA = 0.05
DEFAULT_COST_RATIO = 1.5

_migration_span_attrs: ContextVar[dict[str, Any] | None] = ContextVar(
    "orya_llm_migration_span_attrs", default=None
)
_rolled_back: dict[str, str] = {}
_outcomes: dict[str, dict[str, dict[str, float]]] = {}
_stats: dict[str, Any] = {}


@dataclass(frozen=True)
class MigrationSpec:
    """One rollout definition (DB row or config entry)."""

    migration_id: str
    old_model: str
    new_model: str
    old_provider: str | None = None
    new_provider: str | None = None
    sticky_salt: str = ""
    phase_pct: int = 0
    status: str = "prepared"
    config: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(
        cls, migration_id: str, entry: Mapping[str, Any]
    ) -> MigrationSpec | None:
        """Build a definition from a DB row or config mapping; skip bad entries."""
        if not isinstance(entry, Mapping):
            return None
        old_model = entry.get("old_model")
        new_model = entry.get("new_model")
        if not isinstance(old_model, str) or not old_model:
            return None
        if not isinstance(new_model, str) or not new_model:
            return None
        phase = entry.get("phase_pct", 0)
        try:
            phase = int(phase)
        except (TypeError, ValueError):
            return None
        if phase not in (0, *PHASES):
            return None
        status = str(entry.get("status") or "prepared")
        if status not in STATUSES:
            return None
        config = entry.get("config")
        if not isinstance(config, Mapping):
            config = {}
        return cls(
            migration_id=str(migration_id),
            old_model=old_model,
            new_model=new_model,
            old_provider=entry.get("old_provider") or None,
            new_provider=entry.get("new_provider") or None,
            sticky_salt=str(entry.get("sticky_salt") or ""),
            phase_pct=phase,
            status=status,
            config=dict(config),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "old_model": self.old_model,
            "new_model": self.new_model,
            "old_provider": self.old_provider,
            "new_provider": self.new_provider,
            "sticky_salt": self.sticky_salt,
            "phase_pct": self.phase_pct,
            "status": self.status,
            "config": dict(self.config),
        }


@dataclass(frozen=True)
class MigrationSelection:
    """Result of a per-turn migration lookup (no-op when nothing applies)."""

    model: str
    provider: str | None = None
    migration_id: str = ""
    in_canary: bool = False
    phase_pct: int = 0
    sticky_key_hash: str = ""
    from_snapshot: bool = False
    rolled_back: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "provider": self.provider,
            "migration_id": self.migration_id,
            "in_canary": self.in_canary,
            "phase_pct": self.phase_pct,
            "sticky_key_hash": self.sticky_key_hash,
            "from_snapshot": self.from_snapshot,
            "rolled_back": self.rolled_back,
        }


def _enabled() -> bool:
    return get_settings().llm_migration_enabled


def reset_migration_state() -> None:
    """Clear process-local canary/rollback state (tests and process restarts)."""
    _rolled_back.clear()
    _outcomes.clear()
    _stats.clear()
    _migration_span_attrs.set(None)


def get_migration_stats() -> dict[str, Any]:
    """Snapshot of process-local counters for ``/metrics`` and admin reads."""
    return {
        "assignments": dict(_stats.get("assignments", {})),
        "outcomes": dict(_stats.get("outcomes", {})),
        "rollbacks": dict(_stats.get("rollbacks", {})),
        "snapshots": int(_stats.get("snapshots", 0)),
        "cost_usd": dict(_stats.get("cost_usd", {})),
        "phase": dict(_stats.get("phase", {})),
    }


def peek_migration_attrs() -> dict[str, Any] | None:
    """Attributes staged for the current turn's ``llm.call`` spans."""
    return _migration_span_attrs.get()


def configured_migrations() -> dict[str, MigrationSpec]:
    """Resolve definitions from the YAML block and the env JSON override."""
    raw: dict[str, Any] = {
        str(key): value for key, value in llm_migration_block().items()
    }
    payload = get_settings().llm_migration_config_json
    if payload:
        try:
            parsed = json.loads(payload)
        except (TypeError, ValueError):
            logger.warning("ignoring invalid ORYA_LLM_MIGRATION_CONFIG JSON")
        else:
            if isinstance(parsed, dict):
                raw.update({str(key): value for key, value in parsed.items()})
    result: dict[str, MigrationSpec] = {}
    for migration_id, entry in raw.items():
        spec = MigrationSpec.from_mapping(migration_id, entry)
        if spec is not None:
            result[migration_id] = spec
    return result


def _definition_from_row(row: Mapping[str, Any]) -> MigrationSpec | None:
    return MigrationSpec.from_mapping(
        str(row["migration_id"]),
        {
            "old_model": row.get("old_model"),
            "new_model": row.get("new_model"),
            "old_provider": row.get("old_provider"),
            "new_provider": row.get("new_provider"),
            "sticky_salt": row.get("sticky_salt"),
            "phase_pct": row.get("phase_pct", 0),
            "status": row.get("status", "prepared"),
            "config": row.get("config") or {},
        },
    )


def _effective(definition: MigrationSpec | None) -> MigrationSpec | None:
    """Overlay a process-local rollback when the DB/config still says active."""
    if definition is None or definition.migration_id not in _rolled_back:
        return definition
    return replace(definition, status="rolled_back", phase_pct=0)


async def get_migration(migration_id: str) -> MigrationSpec | None:
    """Return the effective definition (DB wins over config fallback)."""
    if _enabled():
        try:
            from app.db.llm_migration import get_migration as db_get_migration

            row = await db_get_migration(migration_id)
            if row is not None:
                definition = _definition_from_row(row)
                if definition is not None:
                    return _effective(definition)
        except Exception as exc:
            logger.warning("LLM migration lookup degraded (database): %s", exc)
    return _effective(configured_migrations().get(migration_id))


async def list_migrations() -> list[MigrationSpec]:
    """All effective definitions: DB rows plus config-only migrations."""
    result = configured_migrations()
    if _enabled():
        try:
            from app.db.llm_migration import list_migrations as db_list_migrations

            for row in await db_list_migrations():
                definition = _definition_from_row(row)
                if definition is not None:
                    result[definition.migration_id] = definition
        except Exception as exc:
            logger.warning("LLM migration list degraded (database): %s", exc)
    effective = [
        value
        for key in sorted(result)
        if (value := _effective(result[key])) is not None
    ]
    return effective


async def upsert_migration(
    migration_id: str,
    *,
    old_model: str,
    new_model: str,
    old_provider: str | None = None,
    new_provider: str | None = None,
    sticky_salt: str = "",
    phase_pct: int = 0,
    status: str = "prepared",
    config: dict[str, Any] | None = None,
) -> MigrationSpec:
    """Persist an admin-created rollout; raises when the DB is unavailable."""
    from app.db.llm_migration import upsert_migration as db_upsert_migration

    row = await db_upsert_migration(
        migration_id,
        old_model=old_model,
        new_model=new_model,
        old_provider=old_provider,
        new_provider=new_provider,
        sticky_salt=sticky_salt,
        phase_pct=phase_pct,
        status=status,
        config=config or {},
    )
    _stats.setdefault("phase", {})[migration_id] = int(row["phase_pct"])
    _rolled_back.pop(migration_id, None)
    definition = _definition_from_row(row)
    if definition is None:  # pragma: no cover - validated before persistence
        raise RuntimeError(f"invalid migration definition {migration_id!r}")
    return definition


async def ramp_migration(migration_id: str, phase_pct: int) -> MigrationSpec | None:
    """Move the canary ramp forward to one of the allowed phases."""
    if phase_pct not in PHASES:
        raise ValueError(f"phase_pct must be one of {PHASES}")
    current = await get_migration(migration_id)
    if current is None:
        return None
    if phase_pct <= current.phase_pct:
        raise ValueError("phase_pct must be greater than the current phase")
    from app.db.llm_migration import set_phase as db_set_phase

    row = await db_set_phase(migration_id, phase_pct, status="active") or {
        "migration_id": migration_id,
        "old_model": current.old_model,
        "new_model": current.new_model,
        "old_provider": current.old_provider,
        "new_provider": current.new_provider,
        "sticky_salt": current.sticky_salt,
        "phase_pct": phase_pct,
        "status": "active",
        "config": current.config,
    }
    _stats.setdefault("phase", {})[migration_id] = phase_pct
    _rolled_back.pop(migration_id, None)
    definition = _definition_from_row(row)
    if definition is None:  # pragma: no cover - validated before persistence
        raise RuntimeError(f"invalid migration definition {migration_id!r}")
    emit_span(
        span_type="llm.migration.ramp",
        name=f"llm.migration.ramp:{migration_id}",
        attributes={
            "llm.migration.id": migration_id,
            "llm.migration.phase": phase_pct,
        },
    )
    return definition


async def rollback_migration(
    migration_id: str, reason: str = "manual"
) -> MigrationSpec | None:
    """Stop all canary traffic; snapshotted sessions return to their own model."""
    current = await get_migration(migration_id)
    if current is None:
        return None
    _rolled_back[migration_id] = reason or "manual"
    rollbacks = _stats.setdefault("rollbacks", {})
    rollbacks[(migration_id, reason)] = rollbacks.get((migration_id, reason), 0) + 1
    try:
        from app.db.llm_migration import mark_rolled_back as db_mark_rolled_back

        row = await db_mark_rolled_back(migration_id)
    except Exception as exc:
        logger.warning("LLM migration rollback degraded (database): %s", exc)
        row = None
    emit_span(
        span_type="llm.migration.rollback",
        name=f"llm.migration.rollback:{migration_id}",
        attributes={
            "llm.migration.id": migration_id,
            "llm.migration.reason": reason,
            "llm.migration.rolled_back": True,
        },
    )
    if row is not None:
        definition = _definition_from_row(row)
        if definition is not None:
            return definition
    return MigrationSpec(
        migration_id=migration_id,
        old_model=current.old_model,
        new_model=current.new_model,
        old_provider=current.old_provider,
        new_provider=current.new_provider,
        sticky_salt=current.sticky_salt,
        phase_pct=0,
        status="rolled_back",
        config=current.config,
    )


def bucket_for(spec: MigrationSpec, sticky_key: str) -> tuple[float, str]:
    """Deterministic bucket in [0, 1) and its PII-free hex fingerprint."""
    fingerprint = hashlib.sha256(
        f"{spec.sticky_salt}|{spec.migration_id}|{sticky_key}".encode()
    ).hexdigest()
    position = int.from_bytes(bytes.fromhex(fingerprint[:16]), "big") / float(1 << 64)
    return position, fingerprint[:16]


def _selection_attrs(selection: MigrationSelection) -> dict[str, Any]:
    return {
        "llm.migration.id": selection.migration_id,
        "llm.migration.phase": selection.phase_pct,
        "llm.migration.canary": selection.in_canary,
        "llm.migration.bucket_hash": selection.sticky_key_hash,
        "llm.migration.rolled_back": selection.rolled_back,
    }


@contextmanager
def migration_span_context(selection: MigrationSelection | None) -> Iterator[None]:
    """Bind P-10 span attributes for one turn (reset on exit, like P-09)."""
    if selection is None or not selection.migration_id:
        yield
        return
    token = _migration_span_attrs.set(_selection_attrs(selection))
    try:
        yield
    finally:
        _migration_span_attrs.reset(token)


def _stage_selection(selection: MigrationSelection) -> None:
    set_pending_span_attributes(_selection_attrs(selection))


async def _snapshot_for(
    spec: MigrationSpec, session_id: str | None
) -> dict[str, Any] | None:
    if not session_id:
        return None
    try:
        from app.db.llm_migration import get_snapshot as db_get_snapshot

        return await db_get_snapshot(spec.migration_id, session_id)
    except Exception as exc:
        logger.warning("LLM migration snapshot lookup degraded: %s", exc)
        return None


async def _write_snapshot(
    spec: MigrationSpec,
    session_id: str,
    requested_model: str,
    requested_provider: str | None,
    prompt_version: str | None,
    assignment: Mapping[str, Any] | None,
) -> None:
    try:
        from app.db.llm_migration import insert_snapshot as db_insert_snapshot

        result = await db_insert_snapshot(
            spec.migration_id,
            session_id,
            old_model=requested_model,
            old_provider=requested_provider,
            prompt_version=prompt_version,
            assignment=dict(assignment or {}),
        )
        if result is not None:
            _stats["snapshots"] = int(_stats.get("snapshots", 0)) + 1
    except Exception as exc:
        logger.warning("LLM migration snapshot write degraded: %s", exc)


async def resolve_migration(
    requested_model: str | None = None,
    requested_provider: str | None = None,
    *,
    sticky_key: str = "",
    session_id: str | None = None,
    prompt_version: str | None = None,
    assignment: Mapping[str, Any] | None = None,
    migration_id: str | None = None,
) -> MigrationSelection:
    """Resolve the per-turn model after A/B overrides and before the budget router.

    An explicit ``requested_model`` that differs from the rollout's old alias
    wins (intentional override). A session already in the canary keeps its
    assignment; after rollback it receives its own snapshotted model back.
    """
    fallback = MigrationSelection(
        model=requested_model or "", provider=requested_provider
    )
    if not _enabled():
        return fallback

    spec: MigrationSpec | None = None
    if migration_id:
        spec = await get_migration(migration_id)
    else:
        candidates = [
            item
            for item in await list_migrations()
            if item.status in ("active", "rolled_back")
            and (not requested_model or item.old_model == requested_model)
        ]
        if candidates:
            spec = sorted(candidates, key=lambda item: item.migration_id)[0]
    if spec is None:
        return fallback
    if requested_model and requested_model != spec.old_model:
        return fallback

    snapshot = await _snapshot_for(spec, session_id)
    reason = _rolled_back.get(spec.migration_id)
    if reason or spec.status == "rolled_back":
        if snapshot is not None and snapshot.get("in_canary", True):
            selection = MigrationSelection(
                model=str(snapshot.get("old_model") or spec.old_model),
                provider=snapshot.get("old_provider"),
                migration_id=spec.migration_id,
                phase_pct=0,
                sticky_key_hash=bucket_for(spec, sticky_key)[1],
                from_snapshot=True,
                rolled_back=True,
            )
            _stage_selection(selection)
            return selection
        return fallback

    if snapshot is not None:
        in_canary = bool(snapshot.get("in_canary", True))
        selection = MigrationSelection(
            model=spec.new_model if in_canary else spec.old_model,
            provider=spec.new_provider if in_canary else spec.old_provider,
            migration_id=spec.migration_id,
            in_canary=in_canary,
            phase_pct=spec.phase_pct,
            sticky_key_hash=bucket_for(spec, sticky_key)[1],
            from_snapshot=True,
        )
        _stage_selection(selection)
        return selection

    if spec.status != "active" or spec.phase_pct not in PHASES:
        return fallback
    position, fingerprint = bucket_for(spec, sticky_key)
    if position >= spec.phase_pct / 100.0:
        control = MigrationSelection(
            model=spec.old_model,
            provider=spec.old_provider,
            migration_id=spec.migration_id,
            in_canary=False,
            phase_pct=spec.phase_pct,
            sticky_key_hash=fingerprint,
        )
        assignments = _stats.setdefault("assignments", {})
        key = (spec.migration_id, spec.phase_pct, "control")
        assignments[key] = assignments.get(key, 0) + 1
        _stage_selection(control)
        return control

    if session_id:
        await _write_snapshot(
            spec,
            session_id,
            requested_model or spec.old_model,
            requested_provider,
            prompt_version,
            assignment,
        )
    selection = MigrationSelection(
        model=spec.new_model,
        provider=spec.new_provider,
        migration_id=spec.migration_id,
        in_canary=True,
        phase_pct=spec.phase_pct,
        sticky_key_hash=fingerprint,
    )
    assignments = _stats.setdefault("assignments", {})
    key = (spec.migration_id, spec.phase_pct, "canary")
    assignments[key] = assignments.get(key, 0) + 1
    _stats.setdefault("phase", {})[spec.migration_id] = spec.phase_pct
    emit_span(
        span_type="llm.migration.select",
        name=f"llm.migration.select:{spec.migration_id}",
        attributes={
            "llm.migration.id": spec.migration_id,
            "llm.migration.phase": spec.phase_pct,
            "llm.migration.canary": True,
            "llm.migration.bucket_hash": fingerprint,
        },
    )
    _stage_selection(selection)
    return selection


async def record_outcome(
    migration_id: str,
    *,
    in_canary: bool,
    success: bool,
    cost_usd: float = 0.0,
) -> None:
    """Score one turn and auto-rollback on canary regression (best-effort)."""
    if not _enabled() or not migration_id:
        return
    arm = "canary" if in_canary else "control"
    spec = await get_migration(migration_id)
    if spec is None or _rolled_back.get(migration_id):
        return
    counters = _outcomes.setdefault(
        migration_id,
        {
            "canary": {"turns": 0.0, "errors": 0.0, "cost": 0.0},
            "control": {"turns": 0.0, "errors": 0.0, "cost": 0.0},
        },
    )
    bucket = counters[arm]
    bucket["turns"] += 1
    bucket["errors"] += 0.0 if success else 1.0
    bucket["cost"] += float(cost_usd or 0.0)
    outcomes = _stats.setdefault("outcomes", {})
    outcome_key = (migration_id, arm, "ok" if success else "error")
    outcomes[outcome_key] = outcomes.get(outcome_key, 0) + 1
    costs = _stats.setdefault("cost_usd", {})
    cost_key = (migration_id, arm)
    costs[cost_key] = costs.get(cost_key, 0.0) + float(cost_usd or 0.0)
    _stats.setdefault("assignments", {}).setdefault(
        (migration_id, spec.phase_pct, arm), 0
    )

    min_samples = _config_number(spec, "min_samples", DEFAULT_MIN_SAMPLES, int)
    delta = _config_number(spec, "error_rate_delta", DEFAULT_ERROR_RATE_DELTA, float)
    ratio = _config_number(spec, "cost_ratio", DEFAULT_COST_RATIO, float)
    canary = counters["canary"]
    control = counters["control"]
    if canary["turns"] < min_samples or control["turns"] < min_samples:
        return
    canary_errors = canary["errors"] / canary["turns"]
    control_errors = control["errors"] / control["turns"]
    canary_cost = canary["cost"] / canary["turns"]
    control_cost = control["cost"] / control["turns"]
    reason = ""
    if canary_errors > control_errors + delta:
        reason = "error_rate"
    elif control_cost > 0 and canary_cost > control_cost * ratio:
        reason = "cost"
    if reason:
        await rollback_migration(migration_id, reason=reason)


def _config_number(
    spec: MigrationSpec, key: str, default: float, kind: type
) -> float | int:
    value = spec.config.get(key, default)
    try:
        return kind(value)
    except (TypeError, ValueError):
        return default
