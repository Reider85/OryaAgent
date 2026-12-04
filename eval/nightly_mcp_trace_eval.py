"""Nightly offline-eval for MCP trace completeness (P-29).

Scores a JSONL snapshot of ``mcp.call`` spans with the shared scorer in
``app.core.mcp_trace_eval`` and exits non-zero when the root-joined trace
share is below the threshold. No production data leaves the machine.

Usage::

    python -m eval.nightly_mcp_trace_eval
    python eval/nightly_mcp_trace_eval.py --dataset eval/datasets/mcp_trace_completeness.jsonl --min 0.95
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow ``python eval/nightly_mcp_trace_eval.py``
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.mcp_trace_eval import (  # noqa: E402
    compute_trace_completeness,
    load_spans,
)

DEFAULT_DATASET = (
    Path(__file__).resolve().parent / "datasets" / "mcp_trace_completeness.jsonl"
)


def build_parser() -> argparse.ArgumentParser:
    """CLI flags — every path and the threshold are overridable."""
    parser = argparse.ArgumentParser(description="P-29 nightly MCP trace eval")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--min", type=float, default=0.95)
    parser.add_argument("--out", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Score the snapshot, optionally write it and return a CI exit code."""
    args = build_parser().parse_args(argv)
    score = compute_trace_completeness(load_spans(args.dataset))
    if args.out is not None:
        args.out.write_text(
            json.dumps(
                {
                    "calls": score.calls,
                    "complete": score.complete,
                    "trace_completeness": score.rate,
                    "threshold": args.min,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    print(
        f"trace_completeness={score.rate:.4f} "
        f"calls={score.calls} complete={score.complete} threshold={args.min:.4f}"
    )
    return 0 if score.rate >= args.min and score.calls > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
