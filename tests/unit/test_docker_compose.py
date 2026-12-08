"""Unit tests for A-10 — docker-compose v2 stack structure (no infra needed)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
DOCKERFILE_PATH = REPO_ROOT / "deploy" / "Dockerfile"
DOCKERFILE_POSTGRES_PATH = REPO_ROOT / "deploy" / "Dockerfile.postgres"

INFRA_SERVICES = {"postgres", "redis"}
APP_SERVICES = {"api", "chainlit", "oriahs-mcp", "judge-mcp"}
LSP_SERVICES = {"lsp-full"}
OBSERVABILITY_SERVICES = {
    "db-init",
    "clickhouse",
    "clickhouse-obs-init",
    "minio",
    "langfuse",
    "langfuse-worker",
    "sampler-proxy",
    "prometheus",
    "grafana",
}


def _compose() -> dict:
    return yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))


def _services() -> dict:
    return _compose()["services"]


def test_compose_file_exists():
    assert COMPOSE_PATH.is_file()


def test_required_services_present():
    services = _services()
    expected = INFRA_SERVICES | APP_SERVICES | OBSERVABILITY_SERVICES | LSP_SERVICES
    assert expected <= set(services), f"missing services: {expected - set(services)}"


def test_default_profile_starts_infra_only():
    """A bare `docker compose up -d` must stay infra-only (Makefile/quick-start)."""
    for name, service in _services().items():
        profiles = service.get("profiles") or []
        if not profiles:
            assert name in INFRA_SERVICES, (
                f"service {name!r} has no profiles — a bare `docker compose up -d` "
                "would start it; only postgres/redis may do that (A-10)"
            )


def test_p32_lsp_full_is_an_optional_profile():
    """P-32: the language-server toolchain never joins the default stack."""
    services = _services()
    for name in LSP_SERVICES:
        assert services[name]["profiles"] == ["lsp-full"]
    lsp = services["lsp-full"]
    assert lsp["build"]["dockerfile"] == "deploy/Dockerfile.lsp-full"
    assert lsp["build"]["target"] == "lsp-base"
    dockerfile = REPO_ROOT / "deploy" / "Dockerfile.lsp-full"
    text = dockerfile.read_text(encoding="utf-8")
    assert "clangd" in text
    assert "typescript-language-server" in text
    assert "vscode-langservers-extracted" in text


def test_app_services_behind_app_profile():
    for name in APP_SERVICES:
        assert _services()[name].get("profiles") == ["app"]


def test_judge_mcp_service_is_wired_into_api():
    """P-23: judge-mcp is an app-profile service with an HTTP healthcheck."""
    services = _services()
    judge = services["judge-mcp"]
    assert judge["build"]["dockerfile"] == "deploy/Dockerfile.judge-mcp"
    assert "8766:8766" in judge["ports"]
    assert "/health" in " ".join(judge["healthcheck"]["test"])
    api = services["api"]
    env = api["environment"]
    assert env["JUDGE_MCP_ENABLED"] == "true"
    assert env["JUDGE_MCP_URL"] == "http://judge-mcp:8766"
    assert "judge-mcp" in api["depends_on"]
    assert api["depends_on"]["judge-mcp"]["condition"] == "service_healthy"


def test_observability_services_behind_observability_profile():
    for name in OBSERVABILITY_SERVICES:
        assert _services()[name].get("profiles") == ["observability"]


def test_api_runs_migrations_then_uvicorn():
    command = _services()["api"]["command"]
    if isinstance(command, list):
        command = " ".join(command)
    assert "orya db migrate" in command, "api container must apply migrations on start"
    assert "uvicorn" in command


def test_api_and_chainlit_share_one_image():
    """One image, built once: api builds it, chainlit reuses the tag.

    The default tag is env-overridable (``ORYA_IMAGE``) — the invariant is
    that both services reference the *same* image and only ``api`` carries
    the ``build`` section, so `up --build` produces the tag chainlit runs.
    """
    services = _services()
    assert services["api"]["image"] == services["chainlit"]["image"]
    assert "orya-agent" in services["api"]["image"], services["api"]["image"]
    assert "build" in services["api"]
    assert "build" not in services["chainlit"]


def test_api_env_uses_compose_network_hostnames():
    env = _services()["api"]["environment"]
    assert (
        env["DATABASE_URL"]
        == "postgresql://orya:orya_password@postgres:5432/orya_sessions"
    )
    assert env["REDIS_URL"] == "redis://redis:6379"
    assert env["ORYA_SAMPLER_PROXY_URL"] == "http://sampler-proxy:4321"
    assert env["ORYA_MEMORY_DIR"] == "/data/memory"


def test_api_env_wires_langfuse_export():
    """A-15: the api container exports spans through the sampler-proxy."""
    env = _services()["api"]["environment"]
    assert env["LANGFUSE_HOST"] == "http://sampler-proxy:4321"
    # Interpolated at deploy time; must match LANGFUSE_INIT_PROJECT_* keys.
    assert env["LANGFUSE_PUBLIC_KEY"] == "${LANGFUSE_PUBLIC_KEY:-pk-lf-orya-agent}"
    assert env["LANGFUSE_SECRET_KEY"] == "${LANGFUSE_SECRET_KEY:-sk-lf-orya-agent}"
    assert env["LANGFUSE_DIRECT_URL"] == "${LANGFUSE_DIRECT_URL:-http://langfuse:3000}"


def test_chainlit_targets_api_service():
    env = _services()["chainlit"]["environment"]
    assert env["ORYA_API_URL"] == "http://api:8000"


def test_healthchecks_defined():
    for name in ("postgres", "redis", "api", "chainlit", "langfuse", "sampler-proxy"):
        assert "healthcheck" in _services()[name], f"{name} must have a healthcheck"


def test_chainlit_healthcheck_probes_its_own_port():
    """chainlit listens on 8001 in-container — the old :8000 probe left the
    container unhealthy forever."""
    test_cmd = " ".join(_services()["chainlit"]["healthcheck"]["test"])
    assert ":8001/" in test_cmd, test_cmd


def test_sampler_proxy_builds_from_sibling_repo_and_forwards_to_langfuse():
    service = _services()["sampler-proxy"]
    build = service["build"]
    assert build["context"] == "../OryaObservability"
    assert build["dockerfile"] == "scripts/sampler/Dockerfile"
    assert build["target"] == "sampler-base"
    assert (
        service["environment"]["DOWNSTREAM_URL"]
        == "${SAMPLER_DOWNSTREAM_URL:-http://langfuse:3000}"
    )


def test_langfuse_uses_v3_stack_and_shared_postgres():
    environment = _services()["langfuse"]["environment"]
    assert (
        environment["DATABASE_URL"]
        == "postgresql://orya:orya_password@postgres:5432/langfuse"
    )
    assert environment["CLICKHOUSE_URL"] == "http://clickhouse:8123"
    assert (
        environment["LANGFUSE_INIT_ORG_ID"] == "${LANGFUSE_INIT_ORG_ID:-org-orya-agent}"
    )
    # Dependabot bumps the langfuse images in lockstep — assert the worker
    # stays on the official repo AND tracks the web image's tag instead of
    # pinning a version that every bump redoes.
    web_image = _services()["langfuse"]["image"]
    worker_image = _services()["langfuse-worker"]["image"]
    assert worker_image.startswith("langfuse/langfuse-worker:")
    assert worker_image.rsplit(":", 1)[-1] == web_image.rsplit(":", 1)[-1]


def test_db_init_creates_langfuse_database_idempotently():
    command = " ".join(_services()["db-init"]["command"])
    assert "pg_database" in command, "db-init must check before CREATE DATABASE"
    assert "CREATE DATABASE langfuse" in command


def test_dockerfile_ships_runtime_deps():
    text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert "ripgrep" in text, "grep/glob tools need the ripgrep binary in the image"
    assert "uv sync --no-dev" in text
    assert "uvicorn" in text
    assert "EXPOSE 8000 8001" in text


def test_dockerfile_ships_the_folder_picker_jsx():
    """Chainlit fetches /public/elements/FolderPicker.jsx at runtime."""
    text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert "COPY public ./public" in text
    assert (REPO_ROOT / "public/elements/FolderPicker.jsx").is_file()


@pytest.mark.parametrize("profiles", [(), ("app",)])
def test_docker_compose_config_validates(profiles: tuple[str, ...]):
    """`docker compose config` — guarded: skipped when docker is absent."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker not on PATH")
    args = [docker, "compose"]
    for profile in profiles:
        args.extend(["--profile", profile])
    args.extend(["config", "-q"])
    result = subprocess.run(  # noqa: S603
        args, cwd=REPO_ROOT, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr


# A-17: Tests for new services and environment variables
def test_clickhouse_obs_init_service():
    """A-17: clickhouse-obs-init service exists and has correct properties."""
    services = _services()
    assert "clickhouse-obs-init" in services

    service = services["clickhouse-obs-init"]
    assert "profiles" in service
    assert "observability" in service["profiles"]

    # Should depend on clickhouse being healthy
    assert "depends_on" in service
    assert "clickhouse" in service["depends_on"]
    assert service["depends_on"]["clickhouse"]["condition"] == "service_healthy"

    # Should be one-time init (no restart)
    assert service.get("restart") == "no"

    # Should have the correct entrypoint
    assert "entrypoint" in service
    # clickhouse-client is in the third element (index 2)
    assert "clickhouse-client" in service["entrypoint"][2]

    # Should mount the SQL init script
    assert "volumes" in service
    sql_mounts = [vol for vol in service["volumes"] if "01_audit_events_hot.sql" in vol]
    assert len(sql_mounts) == 1


def test_prometheus_service():
    """A-17: prometheus service exists and has correct properties."""
    services = _services()
    assert "prometheus" in services

    service = services["prometheus"]
    assert "profiles" in service
    assert "observability" in service["profiles"]

    # Should use the official prometheus image (tag pinned by dependabot —
    # assert the repo, not the version, so bumps don't redden the suite)
    assert service["image"].startswith("prom/prometheus:")

    # Should restart unless stopped
    assert service.get("restart") == "unless-stopped"

    # Should mount the config file
    assert "volumes" in service
    config_mounts = [vol for vol in service["volumes"] if "prometheus.yml" in vol]
    assert len(config_mounts) == 1

    # Should expose the metrics port
    assert "ports" in service
    port_mappings = [port for port in service["ports"] if ":9090" in port]
    assert len(port_mappings) == 1

    # Should have health check
    assert "healthcheck" in service


def test_grafana_service():
    """P-15: Grafana is file-provisioned behind the observability profile."""
    services = _services()
    assert "grafana" in services
    service = services["grafana"]
    assert service["profiles"] == ["observability"]
    assert service["image"].startswith("grafana/grafana:")
    assert service["restart"] == "unless-stopped"

    provisioning_mounts = [
        vol for vol in service["volumes"] if "grafana/provisioning" in vol
    ]
    assert len(provisioning_mounts) == 1
    assert "/etc/grafana/provisioning:ro" in provisioning_mounts[0]
    assert "healthcheck" in service
    assert service["depends_on"]["prometheus"]["condition"] == "service_healthy"
    assert any("3001" in port and ":3000" in port for port in service["ports"])
    for var in (
        "GF_SECURITY_ADMIN_USER",
        "GF_SECURITY_ADMIN_PASSWORD",
        "GF_USERS_ALLOW_SIGN_UP",
    ):
        assert var in service["environment"]
    assert "grafana_data" in _compose()["volumes"]


def test_env_example_updated_for_p15():
    """P-15: .env.example documents the Grafana knobs."""
    env_example_path = REPO_ROOT / ".env.example"
    if not env_example_path.exists():
        pytest.skip(".env.example not found")
    content = env_example_path.read_text(encoding="utf-8")
    for var in ("GRAFANA_PORT", "GRAFANA_ADMIN_USER", "GRAFANA_ADMIN_PASSWORD"):
        assert var in content


def test_sampler_proxy_new_environment_variables():
    """A-17: sampler-proxy has new A-17 environment variables."""
    services = _services()
    sampler = services["sampler-proxy"]

    # Should have the new audit-related environment variables
    expected_env_vars = [
        "PROMETHEUS_URL",
        "AGENT_OBS_SAMPLER_AUDIT_ENABLED",
        "CLICKHOUSE_HOST",
        "CLICKHOUSE_PORT",
        "CLICKHOUSE_DB",
        "CLICKHOUSE_USER",
        "CLICKHOUSE_PASSWORD",
    ]

    # Check that these are referenced in the environment
    env_section = sampler.get("environment", {})
    for var in expected_env_vars:
        # The variable should either be set directly or referenced with default
        assert var in env_section or f"${var}" in str(env_section)


def test_sampler_proxy_dependency_on_clickhouse_obs_init():
    """A-17: sampler-proxy depends on clickhouse-obs-init."""
    services = _services()
    sampler = services["sampler-proxy"]

    assert "depends_on" in sampler

    # Should depend on clickhouse-obs-init
    assert "clickhouse-obs-init" in sampler["depends_on"]
    assert (
        sampler["depends_on"]["clickhouse-obs-init"]["condition"]
        == "service_completed_successfully"
    )

    # Should still depend on langfuse
    assert "langfuse" in sampler["depends_on"]
    assert sampler["depends_on"]["langfuse"]["condition"] == "service_healthy"


def test_all_observability_services_have_profiles():
    """A-17: All observability services are in the 'observability' profile."""
    services = _services()
    for service_name in OBSERVABILITY_SERVICES:
        if service_name in services:
            service = services[service_name]
            assert "profiles" in service
            assert "observability" in service["profiles"]


def test_env_example_updated_for_a17():
    """A-17: .env.example contains the new environment variables."""
    env_example_path = REPO_ROOT / ".env.example"
    if not env_example_path.exists():
        pytest.skip(".env.example not found")

    content = env_example_path.read_text(encoding="utf-8")

    # Should contain the new A-17 variables
    new_vars = [
        "PROMETHEUS_URL",
        "PROMETHEUS_PORT",
        "CLICKHOUSE_OBS_DB",
        "AGENT_OBS_SAMPLER_AUDIT_ENABLED",
    ]

    for var in new_vars:
        assert var in content


def test_compose_yaml_is_parseable():
    """B-02: Regression test to ensure docker-compose.yml is parseable by yaml.safe_load.

    This test prevents regression of B-01 (YAML indentation issues) by verifying
    that the compose file can be loaded and contains the expected services structure.
    """
    # This should not raise an exception
    compose_data = _compose()

    # Verify the basic structure exists
    assert "services" in compose_data

    # Verify we have the expected minimum number of services
    services = compose_data["services"]
    assert len(services) >= 13, f"Expected at least 13 services, got {len(services)}"

    # Verify key services are present
    expected_services = {
        "postgres",
        "redis",
        "api",
        "chainlit",
        "oriahs-mcp",
        "judge-mcp",
    }
    assert expected_services <= set(services), (
        f"Missing core services: {expected_services - set(services)}"
    )


def test_p13_postgres_wal_archiving_is_configured():
    """P-13: postgres runs wal-g archive_command with S3 env, stays unprofiled."""
    postgres = _services()["postgres"]
    assert not postgres.get("profiles")
    command = " ".join(postgres["command"])
    assert "wal_level=replica" in command
    assert "archive_mode=on" in command
    assert "wal-g wal-push" in command
    env = postgres["environment"]
    assert "WALG_S3_PREFIX" in env and "AWS_ACCESS_KEY_ID" in env


def test_p13_redis_persistence_is_enabled():
    """P-13: Redis has AOF everysec + hourly RDB on a persisted volume."""
    redis = _services()["redis"]
    command = redis["command"]
    assert "--appendonly yes" in command
    assert "--appendfsync everysec" in command
    assert "--save 3600 1" in command
    assert "redis_data:/data" in redis["volumes"]
    assert "redis_data" in _compose()["volumes"]


def test_p13_backup_worker_behind_backup_profile():
    """P-13: the wal-g base-backup worker must not start with bare compose."""
    worker = _services()["backup-worker"]
    assert worker["profiles"] == ["backup"]
    command = " ".join(worker["command"])
    assert "wal-g backup-push" in command
    assert "wal-g delete retain" in command


def test_p13_backup_mounts_and_minio_bucket():
    """P-13: the api container persists backups and MinIO has the archive bucket."""
    api = _services()["api"]
    assert "./data/backups:/data/backups" in api["volumes"]
    assert _compose()["x-orya-app-env"]["ORYA_BACKUP_DIR"] == "/data/backups"
    assert _compose()["x-orya-app-env"]["ORYA_MEMORY_L1_DB"] == (
        "/data/memory/memory_l1.db"
    )
    assert "orya-backups" in _services()["minio"]["command"]


def test_p13_postgres_dockerfile_installs_wal_g():
    """P-13: the postgres image downloads the real wal-g asset and checksums it."""
    text = DOCKERFILE_POSTGRES_PATH.read_text(encoding="utf-8")
    assert "wal-g-linux-amd64.tar.gz" not in text
    assert "WALG_VERSION=v3.0.2" in text
    assert "WALG_ASSET=wal-g-pg-ubuntu-20.04-amd64.tar.gz" in text
    assert "sha256sum -c" in text
    assert 'mv "/usr/local/bin/${WALG_ASSET%.tar.gz}" /usr/local/bin/wal-g' in text
