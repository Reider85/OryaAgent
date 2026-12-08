"""Unit tests for P-15/P-19 — Grafana file-provisioned datasource and dashboards."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parents[2]
PROVISIONING_DIR = REPO_ROOT / "grafana" / "provisioning"
DASHBOARDS_DIR = PROVISIONING_DIR / "dashboards"
EXPECTED_DASHBOARDS = (
    "orya-throughput",
    "orya-latency",
    "orya-cost",
    "orya-errors",
    "orya_memory_health",
)
METRIC_RE = re.compile(r"\borya_[a-z0-9_]+\b")


def _dashboard(stem: str) -> dict:
    return json.loads((DASHBOARDS_DIR / f"{stem}.json").read_text(encoding="utf-8"))


def _yaml(name: str) -> dict:
    return yaml.safe_load((PROVISIONING_DIR / name).read_text(encoding="utf-8"))


def _exposed_metrics() -> set[str]:
    sources = (
        REPO_ROOT / "app" / "api" / "metrics.py",
        REPO_ROOT / "app" / "core" / "observability" / "span_metrics.py",
    )
    texts = [path.read_text(encoding="utf-8") for path in sources]
    exposed = {match for text in texts for match in METRIC_RE.findall(text)}
    if 'f"orya_backup_{key}_total"' in texts[0]:
        exposed.update(
            {
                "orya_backup_create_total",
                "orya_backup_verify_total",
                "orya_backup_restore_total",
                "orya_backup_prune_total",
                "orya_backup_archive_total",
                "orya_backup_failure_total",
            }
        )
    return exposed


def test_provisioned_dashboards_exist_and_are_valid_json():
    assert DASHBOARDS_DIR.is_dir()
    files = sorted(path.name for path in DASHBOARDS_DIR.glob("*.json"))
    assert files == sorted(f"{stem}.json" for stem in EXPECTED_DASHBOARDS)
    for stem in EXPECTED_DASHBOARDS:
        dashboard = _dashboard(stem)
        assert dashboard["uid"] == stem
        assert dashboard["title"].startswith("OryaAgent")
        assert dashboard["panels"]


def test_dashboard_uids_are_unique_and_targets_use_the_provisioned_datasource():
    uids = [_dashboard(stem)["uid"] for stem in EXPECTED_DASHBOARDS]
    assert len(uids) == len(set(uids))

    for stem in EXPECTED_DASHBOARDS:
        for panel in _dashboard(stem)["panels"]:
            assert panel["targets"]
            for target in panel["targets"]:
                assert target["datasource"] == {
                    "type": "prometheus",
                    "uid": "orya-prometheus",
                }
                assert target["expr"]


def test_datasource_points_at_the_compose_prometheus_service():
    data = _yaml("datasources.yml")
    assert data["apiVersion"] == 1
    prometheus = next(
        source for source in data["datasources"] if source["name"] == "Prometheus"
    )
    assert prometheus["uid"] == "orya-prometheus"
    assert prometheus["type"] == "prometheus"
    assert prometheus["access"] == "proxy"
    assert prometheus["url"] == "http://prometheus:9090"
    assert prometheus["isDefault"] is True


def test_dashboard_provider_mounts_the_json_directory():
    data = _yaml("dashboards.yml")
    assert data["apiVersion"] == 1
    provider = data["providers"][0]
    assert provider["type"] == "file"
    assert provider["folder"] == "OryaAgent"
    assert provider["allowUiUpdates"] is False
    assert provider["options"]["path"] == "/etc/grafana/provisioning/dashboards"


def test_every_panel_metric_is_exposed_by_the_metrics_endpoint():
    exposed = _exposed_metrics()
    for stem in EXPECTED_DASHBOARDS:
        for panel in _dashboard(stem)["panels"]:
            for target in panel["targets"]:
                metrics = METRIC_RE.findall(target["expr"])
                assert metrics, f"{stem}: panel {panel['id']} has no orya_ metric"
                assert set(metrics) <= exposed, (
                    f"{stem}: panel {panel['id']} references unexposed metrics "
                    f"{set(metrics) - exposed}"
                )


def test_prometheus_scrapes_sampler_and_api():
    config = yaml.safe_load(
        (REPO_ROOT / "deploy" / "prometheus" / "prometheus.yml").read_text(
            encoding="utf-8"
        )
    )
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    assert "sampler-proxy" in jobs
    assert "orya-api" in jobs
    for name in ("sampler-proxy", "orya-api"):
        static = jobs[name]["static_configs"]
        assert isinstance(static, list) and isinstance(static[0], dict)
    assert jobs["orya-api"]["metrics_path"] == "/metrics"
    assert jobs["sampler-proxy"]["static_configs"][0]["targets"] == [
        "sampler-proxy:9095"
    ]
    assert jobs["orya-api"]["static_configs"][0]["targets"] == ["api:8000"]


def test_readme_and_env_example_document_p15():
    readme = (REPO_ROOT / "docs" / "README_FULL.md").read_text(encoding="utf-8")
    assert "Grafana dashboards" in readme
    assert "grafana/provisioning" in readme
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for var in ("GRAFANA_PORT", "GRAFANA_ADMIN_USER", "GRAFANA_ADMIN_PASSWORD"):
        assert var in env_example
