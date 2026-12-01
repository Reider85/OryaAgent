"""Nightly offline-eval for ``/learn`` (P-19).

Reads only synthetic fixtures and the local JSONL artifacts that ``/learn``
and the session projection write: ``LEARNED.md`` (pattern names + learn
timestamps) and ``{sessions_dir}/*.jsonl`` (later-session mentions). Scores
``eval/datasets/agent_learn_quality.jsonl`` and writes a snapshot consumed
by ``/metrics`` (``orya_learn_reuse_rate``).

Usage::

    python -m eval.nightly_agent_learn_eval
    python eval/nightly_agent_learn_eval.py --dataset eval/datasets/agent_learn_quality.jsonl

Production data is never sent anywhere; the result stays on disk.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

if __package__ in (None, ""):  # allow ``python eval/nightly_agent_learn_eval.py``
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.memory.learn_eval import (  # noqa: E402
    compute_learn_reuse,
    load_dataset,
    score_dataset,
    write_snapshot,
)

DEFAULT_DATASET = (
    Path(__file__).resolve().parent / "datasets" / "agent_learn_quality.jsonl"
)


def build_parser() -> argparse.ArgumentParser:
    """CLI flags — every path is overridable for sandboxed runs."""
    parser = argparse.ArgumentParser(description="P-19 nightly /learn offline-eval")
    parser.add_argument("--memory-dir", type=Path, default=None)
    parser.add_argument("--sessions-dir", type=Path, default=None)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--window-days", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Compute the report, score the dataset and write the snapshot."""
    args = build_parser().parse_args(argv)
    settings = get_settings()
    report = compute_learn_reuse(
        memory_dir=args.memory_dir or settings.memory_dir,
        sessions_dir=args.sessions_dir or settings.sessions_dir,
        window_days=args.window_days or settings.learn_eval_window_days,
    )
    dataset = load_dataset(args.dataset)
    scoring = score_dataset(dataset, report)
    report = replace(
        report, dataset_score=scoring["score"], dataset_records=scoring["records"]
    )
    target = write_snapshot(report, args.out)
    print(
        f"learn_reuse_rate={report.reuse_rate:.4f} "
        f"patterns={report.patterns_total} reused={report.patterns_reused} "
        f"dataset={scoring['passed']}/{scoring['records']} snapshot={target}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
