"""``orya batch`` CLI — HTTP client of the P-20 batch API."""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path
from typing import Any

import httpx

from app.core.config import get_settings

POLL_INTERVAL = 0.5


def _http_client() -> httpx.Client:
    """Build the API client (Bearer token from ORYA_API_TOKEN when set)."""
    token = os.environ.get("ORYA_API_TOKEN") or os.environ.get("ORYA_AUTH_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    base_url = get_settings().api_url or "http://127.0.0.1:8000"
    return httpx.Client(base_url=base_url, headers=headers, timeout=60.0)


def add_batch_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register the ``batch`` subcommand and its run/compare actions."""
    batch = subparsers.add_parser("batch", help="Run and compare prompt batches")
    actions = batch.add_subparsers(dest="batch_command", required=True)
    run = actions.add_parser("run", help="Start an async batch and wait for results")
    run.add_argument("--input", default="prompts.yml", help="prompts YAML file")
    run.add_argument("--output", default="results.jsonl", help="results JSONL file")
    run.add_argument("--session-id", default="cli", help="cost/trace isolation label")
    run.add_argument("--parallel", type=int, default=None, help="concurrent prompts")
    run.add_argument("--poll-interval", type=float, default=POLL_INTERVAL)
    run.add_argument("--max-wait", type=float, default=None, help="seconds to wait")
    compare = actions.add_parser("compare", help="Diff two benchmark runs")
    compare.add_argument("--current", required=True)
    compare.add_argument("--baseline", required=True)
    return batch


def _check(response: httpx.Response) -> dict[str, Any]:
    """Raise a readable error for non-2xx API responses."""
    if response.status_code >= 400:
        raise RuntimeError(f"API {response.status_code}: {response.text[:400]}")
    return response.json()


def _run(args: argparse.Namespace) -> int:
    """POST the async endpoint, poll progress and download the JSONL."""
    source = Path(args.input).expanduser()
    if not source.is_file():
        print(f"batch: prompts file not found: {source}")
        return 1
    payload: dict[str, Any] = {"input": str(source)}
    if args.parallel is not None:
        payload["parallel"] = args.parallel
    max_wait = args.max_wait or float(get_settings().batch_timeout_s)
    deadline = time.monotonic() + max_wait
    last_progress = -1
    with _http_client() as client:
        data = _check(
            client.post(f"/sessions/{args.session_id}/batch/run/async", json=payload)
        )
        job_id = str(data["job_id"])
        print(f"batch job {job_id} started")
        while True:
            status = _check(client.get(f"/batch/status/{job_id}"))
            progress = int(status.get("progress", 0))
            if progress != last_progress:
                print(f"progress: {progress}%")
                last_progress = progress
            if status.get("status") == "completed":
                break
            if status.get("status") == "failed":
                print(f"batch: job failed: {status.get('error', 'unknown error')}")
                return 1
            if time.monotonic() >= deadline:
                print(f"batch: timed out waiting for job {job_id}")
                return 1
            time.sleep(max(0.01, args.poll_interval))
        result = client.get(f"/batch/results/{job_id}")
        if result.status_code >= 400:
            print(f"API {result.status_code}: {result.text[:400]}")
            return 1
        destination = Path(args.output).expanduser()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(result.content)
        print(f"results: {destination}")
    return 0


def _compare(args: argparse.Namespace) -> int:
    """POST two result files to the comparator and print the diff."""
    with _http_client() as client:
        report = _check(
            client.post(
                "/batch/compare",
                json={"current": args.current, "baseline": args.baseline},
            )
        )
    for task in report.get("per_task", []):
        if task.get("status_changed"):
            print(
                f"{task['id']}: {task['status_before']} -> {task['status_after']} "
                f"latency {task['latency_diff_ms']} ms "
                f"cost {task['cost_diff_usd']} USD"
            )
    summary = report.get("summary", {})
    print(
        "summary: "
        f"pass_rate {summary.get('pass_rate_current')} "
        f"(delta {summary.get('pass_rate_delta')}), "
        f"regressed {summary.get('regressed')}"
    )
    return 0


def run_batch_command(args: argparse.Namespace) -> int:
    """Dispatch the selected batch action; return a process exit code."""
    try:
        if args.batch_command == "run":
            return _run(args)
        if args.batch_command == "compare":
            return _compare(args)
        print("batch: unknown action")
        return 2
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        print(f"batch: {exc}")
        return 1
