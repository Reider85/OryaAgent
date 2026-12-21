"""Structure tests for the GitHub Pages site (landing + mkdocs docs).

The published site is assembled by `.github/workflows/pages.yml`:
the static promo landing from `website/` lands at the site root and the
mkdocs-material build of `docs/` is served under `/docs/`.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "pages.yml"
MKDOCS_PATH = ROOT / "mkdocs.yml"
WEBSITE_DIR = ROOT / "website"
LANDING_HTML = WEBSITE_DIR / "index.html"
REPO_URL = "https://github.com/Reider85/OryaAgent"


def _flatten_nav(nav: object) -> list[str]:
    files: list[str] = []
    if isinstance(nav, dict):
        for value in nav.values():
            files.extend(_flatten_nav(value))
    elif isinstance(nav, list):
        for item in nav:
            files.extend(_flatten_nav(item))
    elif isinstance(nav, str):
        files.append(nav)
    return files


def test_pages_workflow_builds_and_deploys_artifact():
    assert WORKFLOW_PATH.is_file(), "missing GitHub Pages workflow"
    workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    triggers = workflow.get("on") or workflow.get(True)
    assert "push" in triggers and "workflow_dispatch" in triggers

    permissions = workflow["permissions"]
    assert permissions["contents"] == "read"
    assert permissions["pages"] == "write"
    assert permissions["id-token"] == "write"

    build = workflow["jobs"]["build"]
    build_steps = "\n".join(
        str(step.get("run", "")) + str(step.get("uses", "")) for step in build["steps"]
    )
    assert "cp -R website/. _site/" in build_steps
    assert "assets/demo.gif" in build_steps
    assert "mkdocs build --strict -d _site/docs" in build_steps
    assert "actions/upload-pages-artifact@v3" in build_steps

    deploy = workflow["jobs"]["deploy"]
    assert deploy["needs"] == "build"
    assert deploy["environment"]["name"] == "github-pages"
    deploy_steps = "\n".join(str(step.get("uses", "")) for step in deploy["steps"])
    assert "actions/deploy-pages@v4" in deploy_steps


def test_mkdocs_config_nav_files_exist_and_excludes_internal_docs():
    assert MKDOCS_PATH.is_file(), "missing mkdocs.yml"
    config = yaml.safe_load(MKDOCS_PATH.read_text(encoding="utf-8"))
    assert config["site_url"] == "https://reider85.github.io/OryaAgent/docs/"
    assert config["docs_dir"] == "docs"
    assert "material" == config["theme"]["name"]

    nav_files = _flatten_nav(config["nav"])
    assert nav_files, "mkdocs nav must not be empty"
    for nav_file in nav_files:
        assert (ROOT / "docs" / nav_file).is_file(), f"nav file missing: {nav_file}"

    excluded = str(config.get("exclude_docs", ""))
    assert "TOPICS_AND_SOCIAL_PREVIEW.md" in excluded
    assert "agents-md-test-plan.md" in excluded


def test_docs_env_page_includes_root_env_reference():
    env_page = ROOT / "docs" / "env.md"
    assert env_page.is_file(), "docs/env.md must exist for the docs nav"
    text = env_page.read_text(encoding="utf-8")
    assert "include" in text and "../ENV.md" in text


def test_landing_page_has_star_cta_and_no_root_absolute_links():
    assert LANDING_HTML.is_file(), "missing website/index.html"
    assert (WEBSITE_DIR / "styles.css").is_file()
    app_js = (WEBSITE_DIR / "app.js").read_text(encoding="utf-8")
    assert "api.github.com/repos/" in app_js
    assert "stargazers_count" in app_js

    html = LANDING_HTML.read_text(encoding="utf-8")
    assert "https://reider85.github.io/OryaAgent/" in html
    assert "https://github.com/Reider85/OryaAgent/stargazers" in html
    assert "data-star-link" in html
    assert 'href="./docs/"' in html
    assert 'src="./assets/demo.gif"' in html

    root_absolute = re.findall(r'(?:href|src)="/(?!/)', html)
    assert not root_absolute, (
        "project Pages site lives under /OryaAgent/ — use relative URLs, "
        f"found root-absolute: {root_absolute}"
    )


def test_readme_links_pages_site_and_keeps_required_references():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "https://reider85.github.io/OryaAgent/" in readme
    assert "docs/README_FULL.md" in readme
    assert "ENV.md" in readme
    assert "assets/demo.gif" in readme


def test_gitignore_ignores_assembled_site():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "/_site" in gitignore


def test_landing_links_to_repo_and_docs():
    html = LANDING_HTML.read_text(encoding="utf-8")
    assert REPO_URL in html
