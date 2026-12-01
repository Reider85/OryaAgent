"""PredictivePlanner: background next-prompt prediction + Heat Cache warmup (P-22)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import get_settings
from app.core.cost_tracker import price_usd
from app.core.llm.factory import get_llm
from app.core.observability.spans import emit_span
from app.core.workflow import predictive_metrics
from app.core.workflow.dpo_trainer import DPOTrainer, get_dpo_trainer, normalize_prompt
from app.core.workflow.prompts import PREDICTIVE_PROMPT
from app.core.workflow.state import Prediction
from app.core.workflow.tri_model import _parse_json, _response_text, _usage

logger = logging.getLogger(__name__)

RECENT_PROMPTS = 5
MAX_HINTS = 3
MAX_PROMPT_CHARS = 2000
MAX_VALUE_CHARS = 4096
SOURCES = ("lsp", "ukb", "memory")
SYSTEM_PROMPT = (
    "You predict the next coding prompt from sanitized history. "
    "Return only the requested JSON object. Never include personal data, "
    "secrets, absolute user paths, emails or phone numbers."
)

_PII_PATTERNS = (
    (
        re.compile(r"\b(?:sk|ghp|gho|xoxb)-[A-Za-z0-9_-]{8,}\b"),
        "<secret>",
    ),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<email>"),
    (re.compile(r"\b(?:\+?\d[\d\s()-]{8,}\d)\b"), "<phone>"),
    (re.compile(r"(?:C:\\Users\\[^\\\s]+|/home/[^/\s]+|/Users/[^/\s]+)"), "<home>"),
)

Lookup = Callable[[str], Awaitable[Any]]


def _sanitize(text: Any, limit: int = MAX_PROMPT_CHARS) -> str:
    """Strip PII-shaped fragments and cap prediction input/output size."""
    value = str(text or "")[:limit]
    for pattern, replacement in _PII_PATTERNS:
        value = pattern.sub(replacement, value)
    return value.strip()


def _hint_key(hint: str, source: str) -> str:
    """Stable, PII-free Heat Cache key for one prefetch hint."""
    digest = hashlib.sha256(_sanitize(hint).encode("utf-8")).hexdigest()[:12]
    return f"predictive:{digest}:{source}"


async def _lsp_lookup(hint: str) -> Any:
    from app.core.lsp.bus import get_lsp_bus

    return await get_lsp_bus().symbol_search(query=hint, limit=5)


async def _ukb_lookup(hint: str) -> Any:
    from app.core.ukb.router import get_ukb_router

    return await get_ukb_router().lookup(hint, top_k=5)


async def _memory_lookup(hint: str) -> Any:
    from app.core.memory.sqlitestore import get_sqlite_store

    store = await get_sqlite_store()
    return await store.search_memories("__predictive__", hint, limit=5)


class PredictivePlanner:
    """Detached prediction loop feeding the DFC Heat Cache (P-22)."""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        dfc: Any | None = None,
        dpo: DPOTrainer | None = None,
        lsp_lookup: Lookup | None = None,
        ukb_lookup: Lookup | None = None,
        memory_lookup: Lookup | None = None,
        tick_s: float | None = None,
    ):
        self._llm = llm
        self._dfc = dfc
        self._dpo = dpo
        self._lookups: dict[str, Lookup] = {
            "lsp": lsp_lookup or _lsp_lookup,
            "ukb": ukb_lookup or _ukb_lookup,
            "memory": memory_lookup or _memory_lookup,
        }
        self.tick_s = tick_s
        self._recent: deque[str] = deque(maxlen=RECENT_PROMPTS)
        self._last_feedback = ""
        self._last_prediction: Prediction | None = None
        self._last_span_id: str | None = None
        self._penalty = 1.0
        self._task: asyncio.Task | None = None

    def _current_dfc(self) -> Any | None:
        if self._dfc is not None:
            return self._dfc
        try:
            from app.core.dfc.dfc import get_dfc

            return get_dfc()
        except Exception as exc:
            logger.debug("P-22 Heat Cache unavailable: %s", exc)
            return None

    def _current_dpo(self) -> DPOTrainer:
        return self._dpo or get_dpo_trainer()

    def start(self) -> asyncio.Task | None:
        """Start the detached tick loop; never raises into the caller."""
        settings = get_settings()
        if not settings.predictive_planner_enabled:
            return None
        if self._task is not None and not self._task.done():
            return self._task
        tick = (
            self.tick_s
            if self.tick_s is not None
            else settings.predictive_planner_tick_s
        )
        if tick <= 0:
            return None
        self._task = asyncio.create_task(
            self._run_loop(tick), name="predictive-planner"
        )
        return self._task

    async def stop(self) -> None:
        """Cancel the tick loop and await its completion."""
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    @property
    def running(self) -> bool:
        """Whether the background task is alive."""
        return self._task is not None and not self._task.done()

    def last_prediction(self) -> Prediction | None:
        """Return the most recent prediction (debug endpoint / tests)."""
        return self._last_prediction

    async def predict_now(self) -> Prediction | None:
        """Force one prediction for the debug endpoint; never raises."""
        try:
            return await self._predict_next()
        except Exception as exc:
            logger.warning("P-22 manual prediction failed: %s", exc)
            return None

    async def _run_loop(self, tick: float) -> None:
        while True:
            await asyncio.sleep(tick)
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                predictive_metrics.count_error()
                predictive_metrics.count_miss()
                emit_span(
                    span_type="predictive_planner.predict",
                    name="predictive_planner.predict",
                    status="error",
                    attributes={"prediction.error": type(exc).__name__},
                )
                logger.warning("P-22 prediction tick failed: %s", exc)

    async def _tick(self) -> None:
        if not get_settings().predictive_planner_enabled:
            return
        prediction = await self._predict_next()
        if prediction is None:
            return
        if prediction.confidence > get_settings().predictive_confidence_threshold:
            await self._prefetch_to_heat(prediction.prefetch_hints)

    async def _predict_next(self) -> Prediction | None:
        """Predict the next prompt from the recent, sanitized prompt ring."""
        recent = list(self._recent)
        if not recent:
            return None
        settings = get_settings()
        rendered = "\n".join(f"- {prompt}" for prompt in recent) or "- (none)"
        prompt = PREDICTIVE_PROMPT.format(
            recent_prompts=rendered,
            last_feedback=_sanitize(self._last_feedback) or "(none)",
        )
        model = self._llm or get_llm(model=settings.predictive_planner_model)
        start = time.time()
        span_id = secrets.token_hex(8)
        try:
            response = await model.ainvoke(
                [
                    SystemMessage(content=SYSTEM_PROMPT),
                    HumanMessage(content=prompt),
                ]
            )
        except Exception:
            emit_span(
                span_type="predictive_planner.predict",
                name="predictive_planner.predict",
                status="error",
                start_time=start,
                span_id=span_id,
                attributes={"prediction.error": "llm_failed"},
            )
            raise
        data = _parse_json(_response_text(response))
        tier = str(data.get("expected_tier", "small")).strip().lower()
        if tier == "tournament":
            tier = "large"
        if tier not in ("small", "large"):
            tier = "small"
        try:
            confidence = float(data.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = min(1.0, max(0.0, confidence)) * self._penalty
        confidence = min(1.0, max(0.0, confidence * self._current_dpo().weight))
        prediction = Prediction(
            predicted_prompt=_sanitize(data.get("predicted_prompt", "")),
            confidence=confidence,
            prefetch_hints=[
                _sanitize(hint, 200) for hint in data.get("prefetch_hints", []) if hint
            ][:MAX_HINTS],
            expected_tier=tier,
        )
        input_tokens, output_tokens = _usage(response)
        alias = settings.predictive_planner_model
        emit_span(
            span_type="predictive_planner.predict",
            name="predictive_planner.predict",
            attributes={
                "prediction.confidence": round(prediction.confidence, 4),
                "prediction.expected_tier": prediction.expected_tier,
                "prediction.hints": len(prediction.prefetch_hints),
                "tokens.input": input_tokens,
                "tokens.output": output_tokens,
                "cost.usd": price_usd(alias, input_tokens, output_tokens),
            },
            model=alias,
            start_time=start,
            span_id=span_id,
        )
        self._last_prediction = prediction
        self._last_span_id = span_id
        return prediction

    async def _prefetch_to_heat(self, hints: list[str]) -> int:
        """Prefetch LSP/UKB/memory hints into Heat Cache in parallel."""
        dfc = self._current_dfc()
        if dfc is None:
            return 0
        selected = [hint for hint in hints if hint][:MAX_HINTS]
        if not selected:
            return 0
        tasks = [
            self._resolve_one(hint, source) for hint in selected for source in SOURCES
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        ttl = get_settings().predictive_heat_ttl_s
        written = 0
        for result in results:
            if isinstance(result, BaseException) or not result:
                continue
            key, value = result
            dfc.heat.put(key, value, ttl_s=ttl)
            written += 1
        predictive_metrics.count_warm(written)
        return written

    async def _resolve_one(self, hint: str, source: str) -> tuple[str, str] | None:
        try:
            payload = await self._lookups[source](hint)
        except Exception as exc:
            logger.debug("P-22 %s prefetch skipped: %s", source, exc)
            return None
        if not payload:
            return None
        text = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, ensure_ascii=False, default=str)
        )
        value = _sanitize(text, MAX_VALUE_CHARS)
        return (_hint_key(hint, source), value) if value else None

    async def feedback(
        self, actual_prompt: str, predicted_prompt: str | None = None
    ) -> bool | None:
        """Observe a turn, score the last prediction and feed preference pairs."""
        if not get_settings().predictive_planner_enabled:
            return None
        actual = _sanitize(actual_prompt)
        if not actual:
            return None
        predictive_metrics.count_turn()
        self._recent.append(actual)
        self._last_feedback = actual
        prediction = self._last_prediction
        confidence = prediction.confidence if prediction else 0.0
        predicted = _sanitize(predicted_prompt) if predicted_prompt else ""
        await self._current_dpo().record(predicted, actual, confidence)
        if not predicted:
            return None

        match = normalize_prompt(predicted) == normalize_prompt(actual)
        if match:
            predictive_metrics.count_hit()
            self._penalty = 1.0
            dfc = self._current_dfc()
            if dfc is not None and prediction is not None:
                for hint in prediction.prefetch_hints[:MAX_HINTS]:
                    for source in SOURCES:
                        if dfc.promote_heat(_hint_key(hint, source)):
                            predictive_metrics.count_promotion()
        else:
            predictive_metrics.count_miss()
            self._penalty *= get_settings().predictive_false_positive_penalty

        emit_span(
            span_type="predictive_planner.predict",
            name="predictive_planner.predict.feedback",
            attributes={
                "prediction.match": "true" if match else "false",
                "prediction.prediction_span_id": self._last_span_id or "",
            },
        )
        return match


_planner: PredictivePlanner | None = None


def get_predictive_planner() -> PredictivePlanner:
    """Return the cached planner (settings are read at call time)."""
    global _planner
    if _planner is None:
        _planner = PredictivePlanner()
    return _planner


def set_predictive_planner(value: PredictivePlanner | None) -> None:
    """Replace or clear the cached planner (tests / explicit reset)."""
    global _planner
    _planner = value


def start_predictive_planner() -> asyncio.Task | None:
    """Lifespan entry point for the P-22 background worker."""
    return get_predictive_planner().start()


async def stop_predictive_planner() -> None:
    """Lifespan shutdown hook for the P-22 background worker."""
    await get_predictive_planner().stop()
