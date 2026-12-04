"""P-31 integration: real pyright-langserver over Content-Length framing."""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

import pytest

from app.core.lsp.bus import LSPClient, LSPServerConfig

pytestmark = pytest.mark.skipif(
    shutil.which("pyright-langserver") is None,
    reason="pyright-langserver is not installed",
)

SOURCE = """def add(a: int, b: int) -> int:
    return a + b


value: int = "not an int"
"""


def _run(coro):
    """Run on a subprocess-capable loop (Windows Selector cannot spawn)."""
    if sys.platform == "win32":
        import asyncio.windows_events as _win

        loop = _win.ProactorEventLoop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()
    return asyncio.run(coro)


def _client() -> LSPClient:
    return LSPClient(
        LSPServerConfig(
            language="python",
            command=["pyright-langserver", "--stdio"],
            file_extensions=[".py"],
            timeout=60,
        )
    )


async def _scenario(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pyright]\ntypeCheckingMode = "standard"\n', encoding="utf-8"
    )
    target = tmp_path / "sample.py"
    target.write_text(SOURCE, encoding="utf-8")

    client = _client()
    await client.start(tmp_path)
    try:
        hover = await client.hover(target, {"line": 0, "character": 4})
        assert hover, "pyright returned no hover payload"

        diagnostics = await client.wait_for_diagnostics(target, timeout=30)
        diagnostics = diagnostics or await client.diagnostics(target)
        assert diagnostics, "pyright published no diagnostics"
        assert any(item.get("severity") == 1 for item in diagnostics), diagnostics
    finally:
        await client.stop()


def test_pyright_hover_and_diagnostics(tmp_path: Path):
    _run(_scenario(tmp_path))
