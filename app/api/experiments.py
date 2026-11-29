"""Experiments API (P-07): admin CRUD, per-variant metrics and verdicts.

Read endpoints work with the config fallback (no database needed). The admin
write path persists to the tenant-isolated ``experiments`` table and maps an
unavailable database to 503, matching the sessions API contract. The
assignment endpoint is a debug aid: the normal path assigns at session
creation (``POST /sessions``).
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.experiments import (
    assign,
    daily_metrics,
    get_experiment,
    list_experiments,
    sequential_verdict,
    upsert_experiment,
)

router = APIRouter(prefix="/experiments", tags=["experiments"])


class VariantInput(BaseModel):
    """One weighted arm of an experiment."""

    name: str = Field(min_length=1)
    weight: float = 1.0
    model: str | None = None
    provider: str | None = None
    prompt_version: str | None = None


class ExperimentCreate(BaseModel):
    """Admin payload for creating or replacing an experiment definition."""

    experiment_id: str = Field(min_length=1)
    name: str = ""
    description: str = ""
    enabled: bool = True
    sticky_salt: str = ""
    variants: list[VariantInput] = Field(default_factory=list)
    sequential_config: dict[str, Any] = Field(default_factory=dict)


def _definition_dict(experiment: Any) -> dict[str, Any]:
    return asdict(experiment)


@router.get("")
async def list_experiments_endpoint() -> dict[str, Any]:
    """All effective experiment definitions (DB rows + config fallback)."""
    return {"items": [_definition_dict(item) for item in await list_experiments()]}


@router.post("", status_code=201)
async def create_experiment(body: ExperimentCreate) -> dict[str, Any]:
    """Create or replace an experiment definition (admin UI write path)."""
    if not body.variants:
        raise HTTPException(status_code=400, detail="at least one variant is required")
    try:
        experiment = await upsert_experiment(
            body.experiment_id,
            name=body.name,
            description=body.description,
            enabled=body.enabled,
            sticky_salt=body.sticky_salt,
            variants=[variant.model_dump() for variant in body.variants],
            sequential_config=body.sequential_config,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return _definition_dict(experiment)


@router.get("/{experiment_id}")
async def get_experiment_endpoint(experiment_id: str) -> dict[str, Any]:
    """Definition plus latest daily metrics and the sequential verdict."""
    experiment = await get_experiment(experiment_id)
    if experiment is None:
        raise HTTPException(
            status_code=404, detail=f"experiment {experiment_id!r} not found"
        )
    return {
        **_definition_dict(experiment),
        "metrics": await daily_metrics(experiment_id),
        "verdict": await sequential_verdict(experiment_id),
    }


@router.get("/{experiment_id}/metrics")
async def experiment_metrics_endpoint(
    experiment_id: str, days: int = Query(7, ge=1, le=90)
) -> dict[str, Any]:
    """Per-variant daily success-rate / avg-cost / avg-steps / satisfaction."""
    return {
        "experiment_id": experiment_id,
        "days": days,
        "items": await daily_metrics(experiment_id, days=days),
    }


@router.post("/{experiment_id}/assign")
async def assign_experiment_endpoint(
    experiment_id: str, sticky_key: str = Query("debug", min_length=1)
) -> dict[str, Any]:
    """Debug the sticky bucket for an identity (no session side effects)."""
    assignment = await assign(experiment_id, sticky_key, emit=False)
    if assignment is None:
        raise HTTPException(
            status_code=404,
            detail=f"experiment {experiment_id!r} not found or disabled",
        )
    return {
        "experiment_id": experiment_id,
        "variant": assignment.variant_name,
        "sticky_key_hash": assignment.sticky_key_hash,
        "overrides": assignment.overrides(),
    }
