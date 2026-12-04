"""Unit test for the nightly release workflow contract (B-05 fix)."""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "nightly.yml"

# softprops/action-gh-release v2.6.2 — the only action that exposes the
# tag_name/name/prerelease/make_latest/body inputs the nightly job needs.
RELEASE_ACTION = "softprops/action-gh-release@3bb12739c298aeb8a4eeaf626c5b8d85266b0e65"


def _workflow() -> dict:
    raw = WORKFLOW.read_text(encoding="utf-8")
    # PyYAML 1.1 reads the top-level `on:` key as boolean True.
    return yaml.safe_load(raw)


def _release_step() -> dict:
    steps = _workflow()["jobs"]["nightly-prerelease"]["steps"]
    return next(
        step for step in steps if step.get("name") == "Create/update nightly release"
    )


def test_nightly_uses_supported_pinned_release_action():
    step = _release_step()
    assert step["uses"] == RELEASE_ACTION
    assert step["with"]["tag_name"] == "${{ steps.ver.outputs.tag }}"
    assert step["with"]["prerelease"] is True
    assert step["with"]["make_latest"] == "false"


def test_nightly_drops_removed_pytooling_releaser():
    # pyTooling/Actions/releaser has no action.yml on modern refs (only r0-r6),
    # so any reference to it fails during "Prepare all required actions".
    assert "pyTooling/Actions/releaser" not in WORKFLOW.read_text(encoding="utf-8")


def test_nightly_resolves_version_without_python_toolchain():
    release_steps = _workflow()["jobs"]["nightly-prerelease"]["steps"]
    raw = "\n".join(str(step) for step in release_steps)
    assert "setup-uv" not in raw
    assert "make version" not in raw
    assert "tomllib" in raw


def test_nightly_scores_mcp_trace_completeness():
    job = _workflow()["jobs"]["mcp-trace-completeness"]
    steps = job["steps"]
    assert any(
        "nightly_mcp_trace_eval.py" in str(step.get("run", "")) for step in steps
    )
    assert any(
        str(step.get("uses", "")).startswith("astral-sh/setup-uv@") for step in steps
    )


def test_nightly_runs_daily_and_on_demand():
    data = _workflow()
    triggers = data.get("on", data.get(True))
    assert "workflow_dispatch" in triggers
    job = data["jobs"]["nightly-prerelease"]
    assert "Reider85/OryaAgent" in job["if"]
