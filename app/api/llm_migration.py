"""LLM-migration API (P-10): admin rollout control and canary introspection.

Definitions are persisted in the tenant-isolated ``llm_migrations`` table;
reads also see config-only definitions when the database is unavailable. The
runtime canary itself is killed by ``ORYA_LLM_MIGRATION_ENABLED`` — these
endpoints remain available so an operator can prepare a rollout before
flipping the switch.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.llm_migration import (
    PHASES,
    bucket_for,
    get_migration,
    get_migration_stats,
    list_migrations,
    ramp_migration,
    rollback_migration,
    upsert_migration,
)

router = APIRouter(prefix="/llm-migrations", tags=["llm-migration"])


class MigrationCreate(BaseModel):
    """Admin payload for a new model/provider rollout."""

    migration_id: str = Field(min_length=1)
    old_model: str = Field(min_length=1)
    new_model: str = Field(min_length=1)
    old_provider: str | None = None
    new_provider: str | None = None
    sticky_salt: str = ""
    config: dict[str, Any] = Field(default_factory=dict)


class RampRequest(BaseModel):
    """Target canary share (one of 1, 5, 25, 50, 100 percent)."""

    phase_pct: int


def _stats_for(migration_id: str) -> dict[str, Any]:
    stats = get_migration_stats()
    return {
        "assignments": {
            f"{key[0]}:{key[1]}:{key[2]}": value
            for key, value in stats["assignments"].items()
            if key[0] == migration_id
        },
        "outcomes": {
            f"{key[0]}:{key[1]}:{key[2]}": value
            for key, value in stats["outcomes"].items()
            if key[0] == migration_id
        },
        "rollbacks": {
            f"{key[0]}:{key[1]}": value
            for key, value in stats["rollbacks"].items()
            if key[0] == migration_id
        },
        "snapshots": stats["snapshots"],
        "cost_usd": {
            f"{key[0]}:{key[1]}": value
            for key, value in stats["cost_usd"].items()
            if key[0] == migration_id
        },
    }


@router.get("")
async def list_migrations_endpoint() -> dict[str, Any]:
    """All effective rollout definitions (DB rows + config fallback)."""
    return {"items": [item.as_dict() for item in await list_migrations()]}


@router.post("", status_code=201)
async def create_migration_endpoint(body: MigrationCreate) -> dict[str, Any]:
    """Create or replace a rollout definition in ``prepared`` state."""
    try:
        definition = await upsert_migration(
            body.migration_id,
            old_model=body.old_model,
            new_model=body.new_model,
            old_provider=body.old_provider,
            new_provider=body.new_provider,
            sticky_salt=body.sticky_salt,
            config=body.config,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return definition.as_dict()


@router.get("/{migration_id}")
async def get_migration_endpoint(migration_id: str) -> dict[str, Any]:
    """Rollout definition plus its process-local canary statistics."""
    definition = await get_migration(migration_id)
    if definition is None:
        raise HTTPException(
            status_code=404, detail=f"migration {migration_id!r} not found"
        )
    return {**definition.as_dict(), "stats": _stats_for(migration_id)}


@router.get("/{migration_id}/bucket")
async def migration_bucket_endpoint(
    migration_id: str, sticky_key: str = Query("debug", min_length=1)
) -> dict[str, Any]:
    """Debug a sticky bucket (no traffic is switched, no snapshot is written)."""
    definition = await get_migration(migration_id)
    if definition is None:
        raise HTTPException(
            status_code=404, detail=f"migration {migration_id!r} not found"
        )
    bucket, fingerprint = bucket_for(definition, sticky_key)
    return {
        "migration_id": migration_id,
        "bucket": bucket,
        "sticky_key_hash": fingerprint,
        "in_canary": bucket < definition.phase_pct / 100.0,
        "phase_pct": definition.phase_pct,
    }


@router.post("/{migration_id}/ramp")
async def ramp_migration_endpoint(
    migration_id: str, body: RampRequest
) -> dict[str, Any]:
    """Advance the canary ramp to the next configured percentage."""
    if body.phase_pct not in PHASES:
        raise HTTPException(
            status_code=400, detail=f"phase_pct must be one of {list(PHASES)}"
        )
    try:
        definition = await ramp_migration(migration_id, body.phase_pct)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    if definition is None:
        raise HTTPException(
            status_code=404, detail=f"migration {migration_id!r} not found"
        )
    return definition.as_dict()


@router.post("/{migration_id}/rollback")
async def rollback_migration_endpoint(migration_id: str) -> dict[str, Any]:
    """Stop canary traffic and restore snapshotted sessions immediately."""
    definition = await rollback_migration(migration_id, reason="manual")
    if definition is None:
        raise HTTPException(
            status_code=404, detail=f"migration {migration_id!r} not found"
        )
    return definition.as_dict()
