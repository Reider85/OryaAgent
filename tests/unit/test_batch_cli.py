"""Unit tests for the P-20 ``orya batch`` CLI contract."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import pytest

from app.core import batch_cli
from app.core.batch_cli import add_batch_parser, run_batch_command


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: dict[str, Any] | None = None,
        content: bytes = b"",
    ) -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.content = content
        self.text = str(self._payload)

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeClient:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def post(self, url: str, json: dict[str, Any] | None = None) -> FakeResponse:
        self.calls.append(("POST", url))
        return self.responses.pop(0)

    def get(self, url: str) -> FakeResponse:
        self.calls.append(("GET", url))
        return self.responses.pop(0)


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="orya")
    add_batch_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["batch", *argv])


def test_parser_contract() -> None:
    args = _parse("run", "--input", "p.yml", "--output", "r.jsonl", "--parallel", "2")
    assert args.batch_command == "run"
    assert args.input == "p.yml" and args.output == "r.jsonl"
    assert args.parallel == 2
    compare = _parse("compare", "--current", "a", "--baseline", "b")
    assert compare.batch_command == "compare"
    assert compare.current == "a" and compare.baseline == "b"


def test_run_polls_status_and_writes_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts = tmp_path / "prompts.yml"
    prompts.write_text("tasks: []\n", encoding="utf-8")
    output = tmp_path / "results.jsonl"
    client = FakeClient(
        [
            FakeResponse(payload={"job_id": "job-1"}),
            FakeResponse(payload={"status": "running", "progress": 50}),
            FakeResponse(payload={"status": "completed", "progress": 100}),
            FakeResponse(content=b'{"id":"a","status":"pass"}\n'),
        ]
    )
    monkeypatch.setattr(batch_cli, "_http_client", lambda: client)
    monkeypatch.setattr(batch_cli.time, "sleep", lambda seconds: None)

    code = run_batch_command(
        _parse(
            "run",
            "--input",
            str(prompts),
            "--output",
            str(output),
            "--poll-interval",
            "0",
        )
    )
    printed = capsys.readouterr().out

    assert code == 0
    assert output.read_bytes() == b'{"id":"a","status":"pass"}\n'
    assert "batch job job-1" in printed
    assert "progress: 50%" in printed and "results:" in printed
    assert [call[1] for call in client.calls] == [
        "/sessions/cli/batch/run/async",
        "/batch/status/job-1",
        "/batch/status/job-1",
        "/batch/results/job-1",
    ]


def test_compare_prints_changed_tasks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = {
        "per_task": [
            {
                "id": "a",
                "status_before": "fail",
                "status_after": "pass",
                "status_changed": True,
                "latency_diff_ms": -10,
                "cost_diff_usd": 0.01,
            },
            {
                "id": "b",
                "status_before": "pass",
                "status_after": "pass",
                "status_changed": False,
            },
        ],
        "summary": {
            "pass_rate_current": 1.0,
            "pass_rate_delta": 0.5,
            "regressed": 0,
        },
    }
    monkeypatch.setattr(
        batch_cli, "_http_client", lambda: FakeClient([FakeResponse(payload=report)])
    )
    assert (
        run_batch_command(
            _parse("compare", "--current", "a.jsonl", "--baseline", "b.jsonl")
        )
        == 0
    )
    printed = capsys.readouterr().out
    assert "a: fail -> pass" in printed
    assert "regressed 0" in printed


def test_run_rejects_missing_prompts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.yml"
    assert run_batch_command(_parse("run", "--input", str(missing))) == 1
    assert "not found" in capsys.readouterr().out


def test_main_wires_batch_subcommand(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main

    monkeypatch.setattr(
        sys, "argv", ["orya", "batch", "compare", "--current", "a", "--baseline", "b"]
    )
    monkeypatch.setattr(batch_cli, "run_batch_command", lambda args: 0)
    with pytest.raises(SystemExit) as exc:
        app.main.main()
    assert exc.value.code == 0
