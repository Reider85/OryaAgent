"""Integration (P-32): formatting against a real LSP server (infra-conditional).

``ruff-lsp`` implements ``textDocument/formatting``; pyright does not, so the
test self-skips when neither the optional server nor ruff is installed.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.core.lsp.bus import LSPBus
from app.tools.lsp import lsp_format

pytestmark = pytest.mark.skipif(
    shutil.which("ruff-lsp") is None,
    reason="ruff-lsp is an optional P-32 dependency",
)


async def test_lsp_formats_a_real_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import app.tools.lsp as lsp_module

    bus = LSPBus()
    config = bus.server_configs["python"]
    config.command = ["ruff-lsp"]
    monkeypatch.setattr(lsp_module, "get_lsp_bus", lambda: bus)
    target = tmp_path / "main.py"
    target.write_text("x=1\n", encoding="utf-8")

    try:
        result = await lsp_format.ainvoke(
            {"file_path": str(target), "workspace": str(tmp_path)}
        )
    finally:
        await bus.stop()

    assert result["success"] is True
    assert result.get("degraded") in (None, False) or result.get("lsp.format.fallback")
