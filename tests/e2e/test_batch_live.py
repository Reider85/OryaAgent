"""Live P-20 benchmark acceptance: run prompts.yml with a real provider."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.batch.runner import BatchRunner
from app.core.config import clear_settings_cache
from app.core.llm.registry import clear_registry_cache

_KEYS = {
    "DEEPSEEK_API_KEY": ("deepseek-chat", "deepseek-chat"),
    "ANTHROPIC_API_KEY": ("claude-haiku-3.5", "claude-sonnet-3.5"),
    "OPENAI_API_KEY": ("gpt-4o-mini", "gpt-4o"),
}
_PROVIDER_BY_KEY = {
    "DEEPSEEK_API_KEY": "deepseek",
    "ANTHROPIC_API_KEY": "anthropic",
    "OPENAI_API_KEY": "openai",
}


@pytest.mark.skipif(
    not any(os.getenv(name) for name in _KEYS),
    reason="no live provider API key - skipping P-20 benchmark",
)
async def test_live_builtin_benchmark_pass_rate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The shipped benchmark must produce 20 rows and pass more than 80%."""
    key_name = next(name for name in _KEYS if os.getenv(name))
    small, large = _KEYS[key_name]
    monkeypatch.setenv("ORYA_LLM_MODEL", large)
    monkeypatch.setenv("ORYA_TIERED_ROUTER_SMALL_MODEL", small)
    monkeypatch.setenv("ORYA_TIERED_ROUTER_LARGE_MODEL", large)
    monkeypatch.setenv("ORYA_COST_BUDGET_DEFAULT_USD", "100.0")
    clear_settings_cache()
    clear_registry_cache()
    try:
        repo_root = Path(__file__).resolve().parents[2]
        prompts = repo_root / "prompts.yml"
        output = tmp_path / "results.jsonl"
        summary = await BatchRunner(tools=[]).run(
            prompts,
            output,
            parallel=4,
            session_id=f"live-{os.getpid()}",
        )
        rows = [
            json.loads(line)
            for line in output.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(rows) == 20
        assert summary.total == 20
        assert {row["status"] for row in rows} <= {
            "pass",
            "fail",
            "error",
            "timeout",
        }
        assert summary.pass_rate > 0.8, summary.to_dict()
    finally:
        clear_registry_cache()
        clear_settings_cache()
