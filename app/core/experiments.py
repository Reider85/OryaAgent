"""Sticky A/B experiments (P-07).

Variant configs come from the ``experiments`` DB table (admin UI) with a
fallback to ``ORYA_EXPERIMENTS_CONFIG`` JSON and the ``experiments:`` block of
``~/.orya/config.yaml`` — the same resolution style as tenant policies
(:mod:`app.core.tenants`). Assignment is a deterministic SHA-256 bucket of the
stable user key (JWT ``sub``, else client IP / anonymous), never
``random.random()``, and is sticky for the lifetime of an experiment.

Every assignment/outcome/feedback emits a span and a process-local counter
rendered on ``/metrics``. Database failures degrade to an in-memory event log
so the agent loop never sees an experiment error (PROD priority postulate).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from app.core.config import experiments_block, get_settings
from app.core.observability.spans import emit_span

logger = logging.getLogger(__name__)

#: Maximum number of events kept in the no-database fallback ring.
MAX_FALLBACK_EVENTS = 5000


@dataclass(frozen=True)
class Variant:
    """One weighted experiment arm; optional model/prompt overrides."""

    name: str
    weight: float = 1.0
    model: str | None = None
    provider: str | None = None
    prompt_version: str | None = None


@dataclass(frozen=True)
class Assignment:
    """Sticky variant chosen for one identity (no raw PII)."""

    experiment_id: str
    variant: Variant
    sticky_key_hash: str

    @property
    def variant_name(self) -> str:
        return self.variant.name

    def overrides(self) -> dict[str, str]:
        """Per-turn overrides accepted by the sessions route."""
        result: dict[str, str] = {}
        if self.variant.model:
            result["model"] = self.variant.model
        if self.variant.provider:
            result["provider"] = self.variant.provider
        if self.variant.prompt_version:
            result["prompt_version"] = self.variant.prompt_version
        return result


@dataclass(frozen=True)
class Experiment:
    """Effective experiment definition from DB/env/YAML."""

    experiment_id: str
    name: str = ""
    description: str = ""
    enabled: bool = True
    sticky_salt: str = ""
    variants: tuple[Variant, ...] = ()
    sequential_config: dict[str, Any] = field(default_factory=dict)

    @property
    def alpha(self) -> float:
        return _positive_float(self.sequential_config.get("alpha"), 0.05)

    @property
    def min_samples(self) -> int:
        value = self.sequential_config.get("min_samples", 30)
        try:
            return max(2, int(value))
        except (TypeError, ValueError):
            return 30

    @classmethod
    def from_mapping(cls, experiment_id: str, raw: Any) -> Experiment | None:
        if not isinstance(raw, dict):
            logger.warning("ignoring invalid experiment %r", experiment_id)
            return None
        variants: list[Variant] = []
        for entry in raw.get("variants") or []:
            if not isinstance(entry, dict) or not str(entry.get("name") or ""):
                continue
            try:
                weight = float(entry.get("weight", 1.0))
            except (TypeError, ValueError):
                weight = 1.0
            variants.append(
                Variant(
                    name=str(entry["name"]),
                    weight=max(0.0, weight),
                    model=_optional_str(entry.get("model")),
                    provider=_optional_str(entry.get("provider")),
                    prompt_version=_optional_str(entry.get("prompt_version")),
                )
            )
        if not variants:
            logger.warning("experiment %r has no valid variants", experiment_id)
            return None
        config = raw.get("sequential_config")
        return cls(
            experiment_id=experiment_id,
            name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            enabled=bool(raw.get("enabled", True)),
            sticky_salt=str(raw.get("sticky_salt") or ""),
            variants=tuple(variants),
            sequential_config=config if isinstance(config, dict) else {},
        )


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _positive_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if 0.0 < parsed < 1.0 else default


_assignment_counts: Counter[tuple[str, str]] = Counter()
_outcome_counts: Counter[tuple[str, str, str]] = Counter()
_feedback_counts: Counter[tuple[str, str, str]] = Counter()
_cost_totals: dict[tuple[str, str], float] = {}
_fallback_events: list[dict[str, Any]] = []


def get_experiment_stats() -> dict[str, Any]:
    """Process-local counters for the Prometheus renderer (P-07)."""
    return {
        "assignments": dict(_assignment_counts.items()),
        "outcomes": dict(_outcome_counts.items()),
        "feedback": dict(_feedback_counts.items()),
        "cost_usd": dict(_cost_totals.items()),
    }


def reset_experiment_stats() -> None:
    """Drop counters and fallback events (tests / explicit reset)."""
    _assignment_counts.clear()
    _outcome_counts.clear()
    _feedback_counts.clear()
    _cost_totals.clear()
    _fallback_events.clear()


def _enabled() -> bool:
    return get_settings().experiments_enabled


def configured_experiments() -> dict[str, Experiment]:
    """Resolve definitions from YAML + ``ORYA_EXPERIMENTS_CONFIG`` JSON."""
    raw: dict[str, Any] = {
        str(key): value for key, value in experiments_block().items()
    }
    payload = get_settings().experiments_config_json
    if payload:
        try:
            parsed = json.loads(payload)
        except (TypeError, ValueError):
            logger.warning("ignoring invalid ORYA_EXPERIMENTS_CONFIG JSON")
        else:
            if isinstance(parsed, dict):
                raw.update({str(key): value for key, value in parsed.items()})
    result: dict[str, Experiment] = {}
    for experiment_id, entry in raw.items():
        experiment = Experiment.from_mapping(experiment_id, entry)
        if experiment is not None:
            result[experiment_id] = experiment
    return result


def _definition_from_row(row: dict[str, Any]) -> Experiment | None:
    return Experiment.from_mapping(
        str(row["experiment_id"]),
        {
            "name": row.get("name"),
            "description": row.get("description"),
            "enabled": row.get("enabled", True),
            "sticky_salt": row.get("sticky_salt"),
            "variants": row.get("variants") or [],
            "sequential_config": row.get("sequential_config") or {},
        },
    )


async def get_experiment(experiment_id: str) -> Experiment | None:
    """Return the effective definition (DB wins over config fallback)."""
    if _enabled():
        try:
            from app.db.experiments import get_experiment as db_get_experiment

            row = await db_get_experiment(experiment_id)
            if row is not None:
                definition = _definition_from_row(row)
                if definition is not None:
                    return definition
        except Exception as exc:
            logger.warning("experiment lookup degraded (database): %s", exc)
    return configured_experiments().get(experiment_id)


async def list_experiments() -> list[Experiment]:
    """All effective definitions: DB rows plus config-only experiments."""
    result = configured_experiments()
    if _enabled():
        try:
            from app.db.experiments import list_experiments as db_list_experiments

            for row in await db_list_experiments():
                definition = _definition_from_row(row)
                if definition is not None:
                    result[definition.experiment_id] = definition
        except Exception as exc:
            logger.warning("experiment list degraded (database): %s", exc)
    return [result[key] for key in sorted(result)]


async def upsert_experiment(
    experiment_id: str,
    *,
    name: str = "",
    description: str = "",
    enabled: bool = True,
    sticky_salt: str = "",
    variants: list[dict[str, Any]] | None = None,
    sequential_config: dict[str, Any] | None = None,
) -> Experiment:
    """Persist an admin-created definition; raises when the DB is unavailable."""
    from app.db.experiments import upsert_experiment as db_upsert

    row = await db_upsert(
        experiment_id,
        name=name,
        description=description,
        enabled=enabled,
        sticky_salt=sticky_salt,
        variants=variants or [],
        sequential_config=sequential_config or {},
    )
    definition = _definition_from_row(row)
    if definition is None:  # pragma: no cover - validated before the write
        raise ValueError(f"invalid experiment definition: {experiment_id!r}")
    return definition


def _sticky_hash(experiment: Experiment, sticky_key: str) -> str:
    seed = f"{experiment.sticky_salt}|{experiment.experiment_id}|{sticky_key}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _bucket_index(experiment: Experiment, sticky_key: str) -> int:
    digest = hashlib.sha256(
        f"{experiment.sticky_salt}|{experiment.experiment_id}|{sticky_key}".encode()
    ).digest()
    position = int.from_bytes(digest[:8], "big") / float(1 << 64)
    weights = [variant.weight for variant in experiment.variants]
    total = sum(weights)
    if total <= 0:
        return 0
    target = position * total
    cumulative = 0.0
    for index, weight in enumerate(weights):
        cumulative += weight
        if target < cumulative:
            return index
    return len(weights) - 1


async def default_experiment() -> Experiment | None:
    """First enabled experiment (by id) for automatic session assignment."""
    if not _enabled():
        return None
    for experiment in await list_experiments():
        if experiment.enabled:
            return experiment
    return None


async def assignment_for_variant(
    experiment_id: str, variant_name: str, sticky_key: str
) -> Assignment | None:
    """Rebuild an assignment from the session row for a later turn."""
    experiment = await get_experiment(experiment_id)
    if experiment is None:
        return None
    for variant in experiment.variants:
        if variant.name == variant_name:
            return Assignment(
                experiment_id, variant, _sticky_hash(experiment, sticky_key)
            )
    return None


async def assign(
    experiment_id: str, sticky_key: str, *, emit: bool = True
) -> Assignment | None:
    """Choose the sticky variant for ``sticky_key`` (no random sampling)."""
    if not _enabled():
        return None
    experiment = await get_experiment(experiment_id)
    if experiment is None or not experiment.enabled or not sticky_key:
        return None
    key_hash = _sticky_hash(experiment, sticky_key)
    variant = experiment.variants[_bucket_index(experiment, sticky_key)]
    assignment = Assignment(experiment_id, variant, key_hash)
    _assignment_counts[(experiment_id, variant.name)] += 1
    if emit:
        emit_span(
            span_type="experiment.assign",
            name="experiment.assign",
            attributes={
                "experiment.id": experiment_id,
                "experiment.variant": variant.name,
                "experiment.sticky_key_hash": key_hash,
            },
        )
    return assignment


async def record_event(
    *,
    session_id: str,
    assignment: Assignment | None,
    success: bool | None = None,
    cost_usd: float = 0.0,
    steps: int = 0,
) -> None:
    """Score one turn; best-effort DB write + counters + span."""
    if assignment is None or not _enabled():
        return
    experiment_id = assignment.experiment_id
    variant = assignment.variant_name
    try:
        cost = float(cost_usd)
    except (TypeError, ValueError):
        cost = 0.0
    event = {
        "session_id": session_id,
        "experiment_id": experiment_id,
        "variant": variant,
        "sticky_key_hash": assignment.sticky_key_hash,
        "day": datetime.now(UTC).date().isoformat(),
        "success": success,
        "cost_usd": cost,
        "steps": max(0, int(steps or 0)),
        "satisfaction": None,
    }
    _fallback_events.append(event)
    if len(_fallback_events) > MAX_FALLBACK_EVENTS:
        del _fallback_events[: len(_fallback_events) - MAX_FALLBACK_EVENTS]
    status = "ok" if success else "error" if success is False else "unknown"
    _outcome_counts[(experiment_id, variant, status)] += 1
    _cost_totals[(experiment_id, variant)] = (
        _cost_totals.get((experiment_id, variant), 0.0) + cost
    )
    emit_span(
        span_type="experiment.outcome",
        name="experiment.outcome",
        attributes={
            "experiment.id": experiment_id,
            "experiment.variant": variant,
            "experiment.success": bool(success),
            "experiment.cost_usd": cost,
            "experiment.steps": event["steps"],
        },
        status=status,
    )
    try:
        from app.db.experiments import insert_event

        await insert_event(**event)
    except Exception as exc:
        logger.warning("experiment event write degraded (database): %s", exc)


async def set_feedback(session_id: str, rating: int) -> bool:
    """Record a thumbs rating on the latest event of ``session_id``."""
    if not _enabled() or rating not in (-1, 1):
        return False
    row: dict[str, Any] | None = None
    try:
        from app.db.experiments import set_feedback as db_set_feedback

        result = await db_set_feedback(session_id, rating)
        if result is not None:
            row = dict(result)
    except Exception as exc:
        logger.warning("experiment feedback write degraded (database): %s", exc)
    for event in reversed(_fallback_events):
        if event["session_id"] == session_id:
            event["satisfaction"] = rating
            row = row or {
                "experiment_id": event["experiment_id"],
                "variant": event["variant"],
            }
            break
    if row is not None:
        _feedback_counts[
            (str(row["experiment_id"]), str(row["variant"]), str(rating))
        ] += 1
        emit_span(
            span_type="experiment.feedback",
            name="experiment.feedback",
            attributes={
                "experiment.id": str(row["experiment_id"]),
                "experiment.variant": str(row["variant"]),
                "experiment.satisfaction": rating,
            },
        )
    return row is not None


def _aggregate_fallback(experiment_id: str, days: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(UTC).date().toordinal() - max(1, days) + 1
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for event in _fallback_events:
        if event["experiment_id"] != experiment_id:
            continue
        try:
            in_range = date.fromisoformat(str(event["day"])).toordinal() >= cutoff
        except ValueError:
            in_range = False
        if not in_range:
            continue
        key = (str(event["variant"]), str(event["day"]))
        bucket = buckets.setdefault(
            key,
            {
                "variant": key[0],
                "day": key[1],
                "sessions": 0,
                "successes": 0,
                "cost_sum": 0.0,
                "steps_sum": 0,
                "satisfaction_sum": 0.0,
                "feedback_count": 0,
            },
        )
        bucket["sessions"] += 1
        if event["success"] is True:
            bucket["successes"] += 1
        bucket["cost_sum"] += float(event.get("cost_usd") or 0.0)
        bucket["steps_sum"] += int(event.get("steps") or 0)
        if event.get("satisfaction") is not None:
            bucket["satisfaction_sum"] += float(event["satisfaction"])
            bucket["feedback_count"] += 1
    result: list[dict[str, Any]] = []
    for bucket in sorted(
        buckets.values(), key=lambda item: (item["day"], item["variant"])
    ):
        sessions = max(1, bucket["sessions"])
        result.append(
            {
                "variant": bucket["variant"],
                "day": bucket["day"],
                "sessions": bucket["sessions"],
                "successes": bucket["successes"],
                "avg_cost_usd": bucket["cost_sum"] / sessions,
                "avg_steps": bucket["steps_sum"] / sessions,
                "avg_satisfaction": (
                    bucket["satisfaction_sum"] / bucket["feedback_count"]
                    if bucket["feedback_count"]
                    else None
                ),
                "feedback_count": bucket["feedback_count"],
            }
        )
    return result


async def daily_metrics(experiment_id: str, *, days: int = 7) -> list[dict[str, Any]]:
    """Per-variant daily metrics from the DB, with an in-memory fallback."""
    if _enabled():
        try:
            from app.db.experiments import daily_metrics as db_daily_metrics

            rows = await db_daily_metrics(experiment_id, days=days)
            if rows:
                return [
                    {
                        **row,
                        "avg_satisfaction": (
                            float(row["avg_satisfaction"])
                            if row.get("avg_satisfaction") is not None
                            else None
                        ),
                    }
                    for row in rows
                ]
        except Exception as exc:
            logger.warning("experiment metrics degraded (database): %s", exc)
    return _aggregate_fallback(experiment_id, days)


def _normal_cdf(value: float) -> float:
    return 0.5 * math.erfc(-value / math.sqrt(2.0))


def evaluate_sequential(
    experiment: Experiment, metrics: list[dict[str, Any]]
) -> dict[str, Any]:
    """Two-proportion z-test over the aggregated per-variant outcomes.

    A verdict needs at least ``min_samples`` observations per compared arm;
    repeated (sequential) evaluations use the configured fixed alpha. Ties
    and inconclusive samples return ``no_difference`` / ``inconclusive``.
    """
    totals: dict[str, dict[str, int]] = {}
    for row in metrics:
        bucket = totals.setdefault(str(row["variant"]), {"sessions": 0, "successes": 0})
        bucket["sessions"] += int(row.get("sessions") or 0)
        bucket["successes"] += int(row.get("successes") or 0)
    names = [variant.name for variant in experiment.variants]
    eligible = [
        name
        for name in names
        if totals.get(name, {}).get("sessions", 0) >= experiment.min_samples
    ]
    verdict = {
        "verdict": "inconclusive",
        "p_value": None,
        "alpha": experiment.alpha,
        "min_samples": experiment.min_samples,
        "variants": totals,
    }
    if len(eligible) < 2:
        return verdict
    first, second = eligible[0], eligible[1]
    n1, n2 = totals[first]["sessions"], totals[second]["sessions"]
    s1, s2 = totals[first]["successes"], totals[second]["successes"]
    pooled = (s1 + s2) / (n1 + n2)
    standard_error = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n1 + 1.0 / n2))
    if standard_error == 0.0:
        verdict["verdict"] = "no_difference"
        verdict["p_value"] = 1.0
        return verdict
    z_score = (s1 / n1 - s2 / n2) / standard_error
    p_value = 2.0 * (1.0 - _normal_cdf(abs(z_score)))
    verdict["p_value"] = p_value
    verdict["z_score"] = z_score
    if p_value >= experiment.alpha:
        verdict["verdict"] = "no_difference"
    elif s1 / n1 > s2 / n2:
        verdict["verdict"] = f"{first}_wins"
    else:
        verdict["verdict"] = f"{second}_wins"
    return verdict


async def sequential_verdict(experiment_id: str, *, days: int = 7) -> dict[str, Any]:
    """Evaluate sequential significance for one experiment."""
    experiment = await get_experiment(experiment_id)
    if experiment is None:
        return {
            "verdict": "inconclusive",
            "p_value": None,
            "alpha": 0.05,
            "min_samples": 30,
            "variants": {},
        }
    return evaluate_sequential(
        experiment, await daily_metrics(experiment_id, days=days)
    )
