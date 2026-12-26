"""Unit tests for the README structure (docs restructure).

The repo root carries a short, star-facing README.md. The long, user-oriented
guide lives at docs/README_FULL.md and the environment-variable reference at
ENV.md; both are linked from the root README. Ticket ids (M-*/A-*/P-*) are
confined to the Roadmap section of the full guide.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices

from app.core.config import Settings

ROOT = Path(__file__).parents[2]
README_PATH = ROOT / "docs" / "README_FULL.md"
ROOT_README_PATH = ROOT / "README.md"
ENV_PATH = ROOT / "ENV.md"


def _readme() -> str:
    return README_PATH.read_text(encoding="utf-8")


REQUIRED_HEADINGS = (
    "About OryaAgent",
    "Feature Tour",
    "Requirements",
    "Quick Start",
    "Starting and stopping the project",
    "One-command start",
    "Make targets",
    "Stopping",
    "Configuration",
    "Architecture",
    "The Agent Loop",
    "Built-in Tools",
    "Long-term Memory",
    "LLM Providers",
    "Security",
    "Observability",
    "Cost Management",
    "Performance",
    "API Reference",
    "Chainlit UI",
    "CLI",
    "Database & Migrations",
    "Deployment",
    "Production checklist",
    "Backup & DR",
    "Testing",
    "Roadmap & Phases",
    "Contributing",
    "License",
)


def test_readme_has_required_headings():
    text = _readme()
    for heading in REQUIRED_HEADINGS:
        assert heading in text, f"Full README is missing heading: {heading}"


def test_readme_documents_operator_loop_and_deploy_markers():
    text = _readme()
    assert "orya auth token" in text, "operator loop (CLI token minting) not documented"
    assert "Authorization: Bearer" in text, "Bearer auth curl example missing"
    assert "scripts/start.sh" in text, "one-command start script missing"
    assert "scripts/stop.sh" in text, "stop script missing"
    assert "docker compose" in text.lower(), "docker deploy story missing"
    assert "maxmemory" in text, (
        "Redis server-side maxmemory prod note missing (A-07 follow-up)"
    )


def test_readme_links_env_reference_and_demo():
    text = _readme()
    assert "ENV.md" in text, "full README must link the ENV.md reference"
    assert "assets/demo.gif" in text, "full README must embed the demo GIF"


def test_readme_langfuse_section_documents_wiring():
    text = _readme()
    assert "LANGFUSE_HOST" in text
    section = text.split("Langfuse OTLP/HTTP JSON export", 1)[1]
    assert "not wired" not in section, "the exporter is wired — drop the old caveat"
    assert "api/public/otel/v1/traces" in section, "OTLP path must be documented"
    assert "ORYA_LANGFUSE_EXPORT_ENABLED" in section, "kill-switch must be documented"


def test_readme_documents_persistent_agent_modes():
    """P-41: persistent mode, PATCH endpoint, done frame and metric documented."""
    text = _readme()
    assert "sessions.agent_mode" in text
    assert "PATCH /sessions/{id}" in text
    assert '"agent_mode": "build"' in text
    assert "orya_agent_mode_turns_total{mode}" in text
    assert "0007_agent_modes" in text


def test_readme_documents_acp_agent_modes():
    """P-44: ACP availableModes and session/set_mode documented."""
    text = _readme()
    assert "availableModes" in text
    assert "session/set_mode" in text
    assert "current_mode" in text


def test_readme_phase_progress_covers_alpha_tickets():
    text = _readme()
    section = text.split("Roadmap & Phases", 1)[1]
    for i in range(21):  # A-00..A-20 (A-19 prompt cache, A-20 connection pool)
        marker = f"`A-{i:02d}`"
        assert marker in section, f"Roadmap is missing {marker}"


CRITICAL_ENV_VARS = (
    "AUTH_ENABLED",
    "AUTH_SECRET_KEY",
    "RATE_LIMIT_RPM",
    "ORYA_SESSION_LOG_ENCRYPTION_KEY",
    "ORYA_LLM_TRACE_ENABLED",
    "ORYA_SAMPLER_PROXY_URL",
    "DATABASE_URL",
    "REDIS_URL",
    "ORYA_TRUSTED_CLIENTS",
    "ORYA_RLS_ENABLED",
    "LANGFUSE_HOST",
    "ORYA_ENV",
)


def test_env_md_documents_critical_env_vars():
    text = ENV_PATH.read_text(encoding="utf-8")
    for var in CRITICAL_ENV_VARS:
        assert var in text, f"ENV.md is missing {var}"


def _env_aliases_by_field() -> dict[str, list[str]]:
    """Env spellings recognised per Settings field (AliasChoices + Field(env=...))."""
    out: dict[str, list[str]] = {}
    for name, field in Settings.model_fields.items():
        choices: list[str] = []
        alias = field.validation_alias
        if isinstance(alias, AliasChoices):
            choices.extend(c for c in alias.choices if isinstance(c, str))
        extra = field.json_schema_extra
        if isinstance(extra, dict) and isinstance(extra.get("env"), list):
            choices.extend(str(item) for item in extra["env"])
        if choices:
            out[name] = choices
    return out


def test_env_md_documents_every_settings_env_field():
    """Every env-recognised Settings field must appear in the ENV.md reference."""
    text = ENV_PATH.read_text(encoding="utf-8")
    missing = sorted(
        field
        for field, aliases in _env_aliases_by_field().items()
        if not any(alias in text for alias in aliases)
    )
    assert not missing, f"Settings fields missing from ENV.md reference: {missing}"


def test_root_readme_is_short_and_links_everything():
    text = ROOT_README_PATH.read_text(encoding="utf-8")
    assert "assets/demo.gif" in text, "root README must embed the demo GIF"
    assert "docs/README_FULL.md" in text, "root README must link the full guide"
    assert "ENV.md" in text, "root README must link ENV.md"
    assert "scripts/start.sh" in text, "root README must show the quick start"
