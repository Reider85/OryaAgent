"""Unit test for P-12 — the weekly chaos workflow contract is versioned in CI."""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "chaos.yml"


def _workflow() -> dict:
    raw = WORKFLOW.read_text(encoding="utf-8")
    # PyYAML 1.1 reads the top-level `on:` key as boolean True.
    return yaml.safe_load(raw)


def test_chaos_workflow_runs_sundays_and_on_demand():
    data = _workflow()
    triggers = data.get("on", data.get(True))
    assert triggers["schedule"] == [{"cron": "0 6 * * 0"}]
    assert "workflow_dispatch" in triggers
    assert data["permissions"] == {"contents": "read"}


def test_chaos_workflow_gates_only_the_simulation_suite():
    data = _workflow()
    job = data["jobs"]["chaos-postconditions"]
    assert "Reider85/OryaAgent" in job["if"]
    assert job["timeout-minutes"] == 15
    assert job["env"]["ORYA_CHAOS_ENABLED"] == "true"
    steps = job["steps"]
    commands = "\n".join(str(step.get("run", "")) for step in steps)
    assert "uv lock --check" in commands
    assert "uv sync --frozen" in commands
    assert "pytest tests/chaos" in commands
    assert "ORYA_ENV=prod" not in commands
    assert "${{ secrets." not in WORKFLOW.read_text(encoding="utf-8")
