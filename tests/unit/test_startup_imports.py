"""Startup import graph guards for the lazy-exports seam."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]

HEAVY = (
    "anthropic",
    "langchain_anthropic",
    "app.core.workflow.tri_model",
    "app.ui.chainlit_app",
)


def test_importing_app_main_skips_heavy_provider_and_ui_sdks():
    code = (
        "import sys, app.main; "
        f"heavy = {HEAVY!r}; "
        "loaded = sorted(set(heavy) & set(sys.modules)); "
        "assert not loaded, loaded"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_lazy_exports_still_resolve():
    from app.batch import BatchRunner, BenchmarkComparator
    from app.core.llm.adapters import build_anthropic, check_health
    from app.core.mcp_config import FALLBACK_CONFIG
    from app.tools import read, write
    from app.ui import on_message

    assert all(
        (
            BatchRunner,
            BenchmarkComparator,
            build_anthropic,
            check_health,
            FALLBACK_CONFIG["fallback_to_grep"] is True,
            read,
            write,
            on_message,
        )
    )
