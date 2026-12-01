"""In-process DPO weight updates for the P-22 predictive planner."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.core.observability.spans import emit_span
from app.core.workflow import predictive_metrics

logger = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"\s+")


def normalize_prompt(text: str) -> str:
    """Normalize a prompt for predicted/actual comparison."""
    return _WHITESPACE.sub(" ", str(text or "")).strip().casefold()


class DPOTrainer:
    """Collect preference pairs and refine a confidence weight in-process."""

    def __init__(self, interval: int = 100, dataset_path: Path | None = None):
        self.interval = max(1, int(interval))
        self.dataset_path = dataset_path
        self.weight = 1.0
        self.updates = 0
        self._pairs: deque[dict[str, Any]] = deque(maxlen=self.interval)
        self._lock = threading.Lock()

    async def record(
        self, predicted: str, actual: str, confidence: float = 0.0
    ) -> bool:
        """Record one pair; return True when an update was triggered."""
        if not predicted or not actual:
            return False
        with self._lock:
            self._pairs.append(
                {
                    "predicted": str(predicted)[:2000],
                    "actual": str(actual)[:2000],
                    "confidence": float(confidence),
                    "recorded_at": time.time(),
                }
            )
            ready = len(self._pairs) >= self.interval
        if not ready:
            return False
        await self.update()
        return True

    async def update(self) -> dict[str, Any]:
        """Recompute the confidence weight from collected pairs."""
        with self._lock:
            pairs = list(self._pairs)
        if not pairs:
            return {"updates": self.updates, "weight": self.weight, "pairs": 0}

        hits = sum(
            1
            for pair in pairs
            if normalize_prompt(pair["predicted"]) == normalize_prompt(pair["actual"])
        )
        rate = hits / len(pairs)
        self.weight = min(1.25, max(0.5, 0.5 + rate))
        self.updates += 1
        predictive_metrics.count_dpo_update()
        await asyncio.to_thread(self._persist, pairs, rate)
        emit_span(
            span_type="predictive_planner.dpo_update",
            name="predictive_planner.dpo_update",
            attributes={
                "dpo.pairs": len(pairs),
                "dpo.accuracy": round(rate, 4),
                "dpo.weight": round(self.weight, 4),
            },
        )
        return {
            "updates": self.updates,
            "weight": self.weight,
            "pairs": len(pairs),
            "accuracy": rate,
        }

    def _persist(self, pairs: list[dict[str, Any]], rate: float) -> None:
        """Append pairs to a JSONL dataset; observability never breaks turns."""
        path = self.dataset_path
        if path is None:
            path = get_settings().memory_dir / "predictive_preferences.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                for pair in pairs:
                    handle.write(json.dumps(pair, ensure_ascii=False) + "\n")
                handle.write(
                    json.dumps(
                        {
                            "kind": "dpo_update",
                            "accuracy": rate,
                            "weight": self.weight,
                            "recorded_at": time.time(),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError as exc:
            logger.warning("P-22 DPO dataset write skipped: %s", exc)


_trainer: DPOTrainer | None = None


def get_dpo_trainer() -> DPOTrainer:
    """Return the cached trainer, created from settings on first use."""
    global _trainer
    if _trainer is None:
        _trainer = DPOTrainer(interval=get_settings().predictive_dpo_interval)
    return _trainer


def set_dpo_trainer(value: DPOTrainer | None) -> None:
    """Replace or clear the cached trainer (tests / explicit reset)."""
    global _trainer
    _trainer = value
