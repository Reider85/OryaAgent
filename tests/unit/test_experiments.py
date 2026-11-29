"""Unit tests for P-07 — sticky A/B assignment, metrics and sequential tests.

The DB is intentionally absent here: the core seam must degrade to its
in-memory fallback rather than failing the turn (PROD priority postulate).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache
from app.core.experiments import (
    Assignment,
    Experiment,
    Variant,
    assign,
    daily_metrics,
    default_experiment,
    get_experiment,
    get_experiment_stats,
    list_experiments,
    record_event,
    reset_experiment_stats,
    sequential_verdict,
    set_feedback,
)
from app.core.observability.spans import clear_span_buffer, get_span_buffer

_MANAGED_ENV_VARS = frozenset(
    {"EXPERIMENTS_ENABLED", "EXPERIMENTS_CONFIG", "RLS_ENABLED", "TENANT_POLICIES"}
)

_CONFIG = {
    "checkout_v2": {
        "name": "Checkout v2",
        "sticky_salt": "salty",
        "variants": [
            {"name": "a", "weight": 0.5},
            {
                "name": "b",
                "weight": 0.5,
                "model": "claude-sonnet-3.5",
                "provider": "anthropic",
                "prompt_version": "v2",
            },
        ],
        "sequential_config": {"alpha": 0.05, "min_samples": 2},
    }
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_experiment_stats()
    clear_span_buffer()
    yield
    reset_experiment_stats()
    clear_span_buffer()
    clear_settings_cache()


def _enable(monkeypatch: pytest.MonkeyPatch, config: dict | None = None) -> None:
    import json

    monkeypatch.setenv("ORYA_EXPERIMENTS_ENABLED", "true")
    if config is not None:
        monkeypatch.setenv("ORYA_EXPERIMENTS_CONFIG", json.dumps(config))
    clear_settings_cache()


# --- config resolution --------------------------------------------------------


async def test_experiments_disabled_by_default():
    assert await assign("checkout_v2", "user:42") is None
    await record_event(
        session_id="s1", assignment=None, success=True, cost_usd=1.0, steps=2
    )
    assert get_experiment_stats() == {
        "assignments": {},
        "outcomes": {},
        "feedback": {},
        "cost_usd": {},
    }


async def test_yaml_and_env_config_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    (tmp_path / "config.yaml").write_text(
        "experiments:\n  yaml_exp:\n    variants:\n      - name: only\n",
        encoding="utf-8",
    )
    _enable(monkeypatch, _CONFIG)
    definitions = await list_experiments()
    ids = {item.experiment_id for item in definitions}
    assert "checkout_v2" in ids and "yaml_exp" in ids
    checkout = await get_experiment("checkout_v2")
    assert checkout is not None and len(checkout.variants) == 2


# --- assignment ---------------------------------------------------------------


async def test_assignment_is_sticky_and_spans_have_no_raw_user_id(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch, _CONFIG)
    first = await assign("checkout_v2", "user:alice")
    second = await assign("checkout_v2", "user:alice")
    assert first is not None and second is not None
    assert first.variant_name == second.variant_name
    assert first.sticky_key_hash == second.sticky_key_hash
    assert "alice" not in first.sticky_key_hash
    for span in get_span_buffer():
        assert "alice" not in str(span.attributes)


async def test_weighted_distribution_uses_both_variants(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch, _CONFIG)
    variants = {
        (await assign("checkout_v2", f"user:{index}")).variant_name
        for index in range(200)
    }
    assert variants == {"a", "b"}


async def test_variant_overrides_and_default_experiment(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch, _CONFIG)
    assignment = await assign("checkout_v2", "user:bob")
    assert assignment is not None
    if assignment.variant_name == "b":
        assert assignment.overrides() == {
            "model": "claude-sonnet-3.5",
            "provider": "anthropic",
            "prompt_version": "v2",
        }
    else:
        assert assignment.overrides() == {}
    default = await default_experiment()
    assert default is not None and default.experiment_id == "checkout_v2"


async def test_disabled_experiment_is_not_assigned(monkeypatch: pytest.MonkeyPatch):
    import json

    config = json.loads(json.dumps(_CONFIG))
    config["checkout_v2"]["enabled"] = False
    _enable(monkeypatch, config)
    assert await assign("checkout_v2", "user:carol") is None


# --- events, metrics and sequential testing ----------------------------------


def _assignment(experiment: Experiment, variant_name: str) -> Assignment:
    variant = next(item for item in experiment.variants if item.name == variant_name)
    return Assignment("checkout_v2", variant, "hash123")


async def test_event_metrics_and_feedback_fallback(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch, _CONFIG)
    experiment = await get_experiment("checkout_v2")
    assert experiment is not None
    for variant, success in (("a", True), ("b", False)):
        await record_event(
            session_id=f"s-{variant}",
            assignment=_assignment(experiment, variant),
            success=success,
            cost_usd=0.01,
            steps=3,
        )
    stats = get_experiment_stats()
    assert stats["assignments"] == {}
    assert stats["outcomes"][("checkout_v2", "a", "ok")] == 1
    assert stats["outcomes"][("checkout_v2", "b", "error")] == 1
    assert stats["cost_usd"][("checkout_v2", "a")] == 0.01
    metrics = await daily_metrics("checkout_v2")
    assert {row["variant"] for row in metrics} == {"a", "b"}
    assert next(row for row in metrics if row["variant"] == "a")["successes"] == 1
    assert await set_feedback("s-a", 1) is True
    thumbs_up = next(row for row in metrics if row["variant"] == "a")
    assert thumbs_up["feedback_count"] == 0  # metrics were read before feedback
    updated = await daily_metrics("checkout_v2")
    assert next(row for row in updated if row["variant"] == "a")["feedback_count"] == 1


async def test_sequential_verdict_reaches_winner(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch, _CONFIG)
    experiment = await get_experiment("checkout_v2")
    assert experiment is not None
    for index in range(2):
        await record_event(
            session_id=f"a-{index}",
            assignment=_assignment(experiment, "a"),
            success=True,
        )
        await record_event(
            session_id=f"b-{index}",
            assignment=_assignment(experiment, "b"),
            success=False,
        )
    verdict = await sequential_verdict("checkout_v2")
    assert verdict["verdict"] == "a_wins"
    assert verdict["p_value"] is not None and verdict["p_value"] < 0.05


async def test_sequential_verdict_is_inconclusive_below_min_samples(
    monkeypatch: pytest.MonkeyPatch,
):
    _enable(monkeypatch, _CONFIG)
    verdict = await sequential_verdict("checkout_v2")
    assert verdict["verdict"] == "inconclusive"
    assert verdict["p_value"] is None


def test_experiment_model_validates_variants():
    experiment = Experiment.from_mapping(
        "x", {"variants": [{"name": "a"}, {"bad": True}]}
    )
    assert experiment is not None
    assert [variant.name for variant in experiment.variants] == ["a"]
    assert Experiment.from_mapping("x", {"variants": []}) is None
    assert isinstance(Variant("a"), Variant)
