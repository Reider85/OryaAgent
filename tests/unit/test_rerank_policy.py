"""Unit tests for P-25 — RerankPolicy skip, cache and fallback chain."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import clear_settings_cache, get_settings
from app.core.memory.md_store import clear_md_store_cache, get_md_store
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.retrieval import rerank_policy as policy_module
from app.core.retrieval.models import (
    LexicalSearchUnavailableError,
    RerankUnavailableError,
    RetrievedChunk,
    VectorStoreUnavailableError,
)
from app.core.retrieval.rerank_metrics import get_rerank_stats, reset_rerank_stats
from app.core.retrieval.rerank_policy import (
    RerankPolicy,
    get_rerank_policy,
    set_rerank_policy,
)

_MANAGED_ENV_VARS = frozenset({"ORYA_ORIAHS_SEARCH_RERANK"})


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    clear_settings_cache()
    set_rerank_policy(None)
    reset_rerank_stats()
    clear_span_buffer()
    clear_md_store_cache()
    yield
    set_rerank_policy(None)
    reset_rerank_stats()
    clear_span_buffer()
    clear_settings_cache()


class FakeUKB:
    """Minimal UKB surface used by the fallback chain."""

    def __init__(self, *, hybrid_errors: int = 0, lexical_error: bool = False):
        self.hybrid_calls: list[bool] = []
        self.lexical_calls = 0
        self._hybrid_errors = hybrid_errors
        self._lexical_error = lexical_error

    async def hybrid_search(
        self,
        query: str,
        *,
        rerank: bool = True,
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        self.hybrid_calls.append(rerank)
        if self._hybrid_errors > 0:
            self._hybrid_errors -= 1
            if len(self.hybrid_calls) == 1:
                raise RerankUnavailableError("reranker down")
            raise VectorStoreUnavailableError("qdrant down")
        return [RetrievedChunk(content=query, source="oriahs")]

    async def lexical_search(
        self,
        query: str,
        *,
        top_k: int = 5,
        session_id: str | None = None,
    ) -> list[RetrievedChunk]:
        self.lexical_calls += 1
        if self._lexical_error:
            raise LexicalSearchUnavailableError("fts5 down")
        return [RetrievedChunk(content=query, source="memory.lexical")]


def _spans(span_type: str) -> list[Any]:
    return [s for s in get_span_buffer() if s.span_type == span_type]


# --- decide() -------------------------------------------------------------


def test_decide_identifier_lookup_skips():
    decision = RerankPolicy().decide("UserService")
    assert decision.apply_rerank is False
    assert decision.reason == "identifier_lookup"
    assert decision.from_cache is False
    assert get_rerank_stats()["skips"]["identifier_lookup"] == 1


def test_decide_short_query_skips():
    decision = RerankPolicy().decide("hello world")
    assert decision.apply_rerank is False
    assert decision.reason == "short_query"


def test_decide_default_applies_rerank():
    decision = RerankPolicy().decide("how to refactor UserService")
    assert decision.apply_rerank is True
    assert decision.top_k_pre == 20
    assert decision.top_k_post == 8
    assert decision.reason == "default"


def test_decision_serializes():
    decision = RerankPolicy().decide("how to refactor UserService")
    assert decision.to_dict() == {
        "apply_rerank": True,
        "from_cache": False,
        "top_k_pre": 20,
        "top_k_post": 8,
        "reason": "default",
    }


def test_rerank_spans_carry_attributes():
    RerankPolicy().decide("UserService")
    RerankPolicy().decide("how to refactor UserService")
    spans = _spans("retrieval.rerank")
    assert len(spans) == 2
    assert spans[0].attributes["retrieval.rerank_applied"] == "false"
    assert spans[0].attributes["retrieval.rerank_cache_hit"] == "false"
    assert spans[1].attributes["retrieval.rerank_applied"] == "true"
    assert spans[1].attributes["retrieval.rerank_reason"] == "default"


# --- LRU cache ------------------------------------------------------------


def test_second_identical_query_is_from_cache():
    policy = RerankPolicy()
    query = "how to refactor UserService"
    assert policy.decide(query).from_cache is False
    decision = policy.decide(query)
    assert decision.from_cache is True
    assert decision.reason == "from_cache"
    assert "true" in {
        s.attributes["retrieval.rerank_cache_hit"] for s in _spans("retrieval.rerank")
    }


def test_cache_hit_rate_target():
    policy = RerankPolicy()
    query = "how to refactor the UserService module"
    for _ in range(20):
        policy.decide(query)
    assert get_rerank_stats()["cache_hit_rate"] > 0.15
    assert policy.get_stats()["cache_hit_rate"] > 0.15


def test_lru_eviction(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RERANK_CACHE_MAX_ENTRIES", "2")
    clear_settings_cache()
    policy = RerankPolicy()
    first, second, third = (
        "how to refactor alpha",
        "how to refactor beta",
        "how to refactor gamma",
    )
    policy.decide(first)
    policy.decide(second)
    policy.decide(third)
    assert policy.get_stats()["size"] == 2
    assert policy.decide(first).from_cache is False
    assert policy.decide(third).from_cache is True


def test_ttl_expiry(monkeypatch: pytest.MonkeyPatch):
    now = [1000.0]
    monkeypatch.setattr(
        policy_module, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    policy = RerankPolicy()
    query = "how to refactor UserService"
    policy.decide(query)
    now[0] += get_settings().rerank_cache_ttl_seconds + 1
    assert policy.decide(query).from_cache is False


def test_concurrent_decide_is_thread_safe():
    policy = RerankPolicy()
    queries = [f"how to refactor module {i}" for i in range(20)]

    def run(index: int) -> None:
        for _ in range(20):
            policy.decide(queries[index % len(queries)])

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(run, range(40)))
    assert policy.get_stats()["size"] <= get_settings().rerank_cache_max_entries
    assert get_rerank_stats()["cache_hits"] > 0


def test_invalidate_drops_all_decisions():
    policy = RerankPolicy()
    query = "how to refactor UserService"
    policy.decide(query)
    assert policy.decide(query).from_cache is True
    policy.invalidate()
    assert policy.get_stats()["generation"] == 1
    assert policy.decide(query).from_cache is False


def test_memory_append_invalidates_cached_decision():
    policy = get_rerank_policy()
    query = "how to refactor UserService"
    policy.decide(query)
    assert policy.decide(query).from_cache is True
    get_md_store().append("PREFERENCES.md", "prefer explicit types")
    assert policy.decide(query).from_cache is False


# --- fallback chain -------------------------------------------------------


async def test_fallback_chain_rerank_to_hybrid_to_lexical():
    ukb = FakeUKB(hybrid_errors=2)
    results = await RerankPolicy().execute_with_fallback(
        "how to refactor UserService", ukb
    )
    assert [chunk.source for chunk in results] == ["memory.lexical"]
    assert ukb.hybrid_calls == [True, False]
    assert ukb.lexical_calls == 1
    assert get_rerank_stats()["fallbacks"] == {"lexical": 1}
    levels = {
        s.attributes["retrieval.fallback_level"] for s in _spans("retrieval.fallback")
    }
    assert levels >= {"hybrid+rerank", "hybrid", "lexical"}


async def test_fallback_degrades_without_raising():
    ukb = FakeUKB(hybrid_errors=2, lexical_error=True)
    results = await RerankPolicy().execute_with_fallback(
        "how to refactor UserService", ukb
    )
    assert results == []
    assert get_rerank_stats()["fallbacks"]["degraded"] == 1
    assert any(
        s.attributes["retrieval.fallback_level"] == "degraded"
        for s in _spans("retrieval.fallback")
    )


async def test_skip_avoids_rerank_call():
    ukb = FakeUKB()
    results = await RerankPolicy().execute_with_fallback("UserService", ukb)
    assert ukb.hybrid_calls == [False]
    assert [chunk.source for chunk in results] == ["oriahs"]


async def test_hybrid_rerank_results_are_trimmed():
    ukb = FakeUKB()
    results = await RerankPolicy().execute_with_fallback(
        "how to refactor UserService", ukb, top_k=2
    )
    assert ukb.hybrid_calls == [True]
    assert len(results) == 1


# --- config ---------------------------------------------------------------


def test_kill_switch(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RERANK_POLICY_ENABLED", "false")
    clear_settings_cache()
    decision = RerankPolicy().decide("UserService")
    assert decision.apply_rerank is True
    assert decision.reason == "disabled"
    assert get_rerank_stats()["skips"] == {}
    assert RerankPolicy().get_stats()["size"] == 0


def test_thresholds_come_from_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RERANK_SHORT_QUERY_MAX_WORDS", "4")
    clear_settings_cache()
    assert RerankPolicy().decide("one two three").reason == "short_query"
    monkeypatch.setenv("ORYA_RERANK_TOP_K_PRE", "30")
    monkeypatch.setenv("ORYA_RERANK_TOP_K_POST", "12")
    clear_settings_cache()
    decision = RerankPolicy().decide("one two three four five")
    assert (decision.top_k_pre, decision.top_k_post) == (30, 12)


def test_singleton_override():
    policy = RerankPolicy()
    assert set_rerank_policy(policy) is None
    assert get_rerank_policy() is policy


def test_ttl_default_is_five_minutes():
    assert get_settings().rerank_cache_ttl_seconds == 300.0
    assert get_settings().rerank_cache_max_entries == 1000
