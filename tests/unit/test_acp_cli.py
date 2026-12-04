"""Unit tests for the P-30 ``orya acp`` CLI wiring."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Keep the repo-root .env and inherited ORYA_* out of the CLI test."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"DATABASE_URL", "LOG_LEVEL"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


def test_acp_parser_registers_command() -> None:
    from app.cli.acp import add_acp_parser

    parser = argparse.ArgumentParser(prog="orya")
    sub = parser.add_subparsers(dest="command")
    add_acp_parser(sub)

    args = parser.parse_args(["acp", "--cwd", "work"])

    assert args.command == "acp"
    assert args.cwd == "work"


def test_main_dispatches_acp_and_quietens_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.cli.acp as acp_cli

    seen: list[str | None] = []

    def _fake_run(args: argparse.Namespace) -> int:
        seen.append(args.cwd)
        return 0

    monkeypatch.setattr(acp_cli, "run_acp_command", _fake_run)
    monkeypatch.setattr(sys, "argv", ["orya", "acp", "--cwd", "work"])

    from app.main import main

    with pytest.raises(SystemExit) as exc:
        main()

    assert exc.value.code == 0
    assert seen == ["work"]
    assert os.environ["ORYA_LLM_TRACE_EXPORTER"] == "off"
