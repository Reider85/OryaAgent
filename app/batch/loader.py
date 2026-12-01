"""Load ``prompts.yml`` benchmark definitions (P-20)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.batch.models import BatchTask


@dataclass
class PromptSet:
    """Parsed benchmark definition."""

    name: str
    description: str
    parallel: int
    default_timeout_s: float
    tasks: list[BatchTask]


def load_prompts(path: str | Path) -> PromptSet:
    """Read and validate a prompts file; raise ``ValueError`` on bad input."""
    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read prompts file {source}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in {source}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("prompts file must be a YAML mapping")

    metadata = raw.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be a mapping")
    try:
        parallel = int(metadata.get("parallel", 4))
        default_timeout_s = float(metadata.get("default_timeout_s", 120))
    except (TypeError, ValueError) as exc:
        raise ValueError("metadata.parallel/default_timeout_s must be numbers") from exc
    if parallel < 1 or default_timeout_s <= 0:
        raise ValueError("metadata.parallel >= 1 and default_timeout_s > 0 required")

    raw_tasks = raw.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("tasks must be a non-empty list")
    tasks: list[BatchTask] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_tasks):
        if not isinstance(item, dict):
            raise ValueError(f"task #{index + 1} must be a mapping")
        task_id = str(item.get("id", "")).strip()
        prompt = str(item.get("prompt", "")).strip()
        if not task_id or not prompt:
            raise ValueError(f"task #{index + 1} needs non-empty id and prompt")
        if task_id in seen:
            raise ValueError(f"duplicate task id {task_id!r}")
        seen.add(task_id)
        criteria = item.get("criteria") or []
        if not isinstance(criteria, list):
            raise ValueError(f"task {task_id}: criteria must be a list")
        timeout = item.get("timeout_s")
        try:
            timeout_s = float(timeout) if timeout is not None else None
        except (TypeError, ValueError) as exc:
            raise ValueError(f"task {task_id}: timeout_s must be a number") from exc
        tasks.append(
            BatchTask(
                id=task_id,
                prompt=prompt,
                criteria=[str(c) for c in criteria],
                expected=str(item["expected"])
                if item.get("expected") is not None
                else None,
                tier=str(item["tier"]) if item.get("tier") is not None else None,
                timeout_s=timeout_s,
                category=str(item.get("category", "")),
            )
        )
    return PromptSet(
        name=str(metadata.get("name", "orya-benchmark")),
        description=str(metadata.get("description", "")),
        parallel=parallel,
        default_timeout_s=default_timeout_s,
        tasks=tasks,
    )


def load_results(path: str | Path) -> dict[str, dict[str, Any]]:
    """Read ``results.jsonl`` into a mapping keyed by task id."""
    source = Path(path)
    results: dict[str, dict[str, Any]] = {}
    with source.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record: Any = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{source}:{line_no}: invalid JSON") from exc
            if not isinstance(record, dict) or not record.get("id"):
                raise ValueError(f"{source}:{line_no}: missing id")
            results[str(record["id"])] = record
    return results
