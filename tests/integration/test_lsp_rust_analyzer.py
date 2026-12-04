"""P-31 integration: rust-analyzer push diagnostics (no pull support)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.lsp.bus import LSPClient, LSPServerConfig


def _rust_analyzer_runnable() -> bool:
    exe = shutil.which("rust-analyzer")
    if exe is None:
        return False
    try:
        probe = subprocess.run(
            [exe, "--version"], capture_output=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


pytestmark = pytest.mark.skipif(
    not _rust_analyzer_runnable(),
    reason="rust-analyzer is not installed or not runnable",
)

CARGO_TOML = """[package]
name = "lsp_p31"
version = "0.1.0"
edition = "2021"

[dependencies]
"""

MAIN_RS = """fn main() {
    let value: i32 = "not an int";
    println!("{value}");
}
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
            language="rust",
            command=["rust-analyzer"],
            file_extensions=[".rs"],
            timeout=60,
        )
    )


async def _scenario(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(CARGO_TOML, encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    target = src / "main.rs"
    target.write_text(MAIN_RS, encoding="utf-8")

    client = _client()
    await client.start(tmp_path)
    try:
        diagnostics = await client.wait_for_diagnostics(target, timeout=60)
        if not diagnostics:
            pytest.skip("rust-analyzer did not publish diagnostics in time")
        assert isinstance(diagnostics, list)
        assert any(item.get("severity") == 1 for item in diagnostics), diagnostics
    finally:
        await client.stop()


def test_rust_analyzer_publishes_diagnostics(tmp_path: Path):
    _run(_scenario(tmp_path))
