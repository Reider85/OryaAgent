"""Unit tests for M-21 — /metrics (Prometheus text) + /tools/cache-stats."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.cache import MemoryCache, set_cache
from app.core.config import clear_settings_cache
from app.core.cost_tracker import add_cost_total, reset_cost_totals
from app.core.memory.learn_eval import reset_learn_eval_cache
from app.core.observability.span_metrics import clear_span_metrics, record_span
from app.core.prefetch import reset_prefetch_stats
from app.core.retrieval.rerank_metrics import (
    count_fallback,
    count_skip,
    record_cache,
    reset_rerank_stats,
)
from app.core.workflow.best_of_n_metrics import reset_best_of_n_stats
from app.mcp.mcp_client_v2 import (
    get_mcp_client_factory,
    reset_mcp_client_factory,
)

_MANAGED_ENV_VARS = frozenset(
    {
        "REDIS_URL",
        "CACHE_BACKEND",
        "CACHE_TTL_SECONDS",
        "ORYA_REDIS_URL",
        "ORYA_CACHE_BACKEND",
        "ORYA_CACHE_TTL_SECONDS",
    }
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox settings and pin a fresh MemoryCache for deterministic stats."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    set_cache(MemoryCache())
    reset_cost_totals()
    clear_span_metrics()
    reset_prefetch_stats()
    reset_rerank_stats()
    reset_best_of_n_stats()
    reset_learn_eval_cache()
    reset_mcp_client_factory()
    yield
    set_cache(None)
    reset_cost_totals()
    clear_span_metrics()
    reset_prefetch_stats()
    reset_rerank_stats()
    reset_best_of_n_stats()
    reset_learn_eval_cache()
    reset_mcp_client_factory()
    clear_settings_cache()


async def _seed_cache_async(reads: int = 1, misses: int = 1) -> None:
    """Drive ``reads`` hits and ``misses`` misses through the read cache."""
    from app.core.cache import build_cache_key, get_cache

    cache = get_cache()
    fresh = build_cache_key("read", {"path": "seed"}, 1)
    await cache.set(fresh, "payload")
    for _ in range(misses):
        await cache.get(build_cache_key("read", {"path": "miss"}, 1))
    for _ in range(reads):
        await cache.get(fresh)


def _seed_cache(reads: int = 1, misses: int = 1) -> None:
    """Sync wrapper: these endpoint tests are sync (TestClient)."""
    asyncio.run(_seed_cache_async(reads, misses))


def test_metrics_is_prometheus_text(client: TestClient):
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in response.headers["content-type"]
    body = response.text
    assert "# HELP orya_tool_cache_hits_total" in body
    assert "# TYPE orya_tool_cache_hits_total counter" in body
    assert "# TYPE orya_tool_cache_misses_total counter" in body
    assert "# TYPE orya_cost_aware_switch_total counter" in body
    assert "# TYPE orya_llm_cost_usd_total counter" in body
    assert "# TYPE orya_langfuse_export_spans_total counter" in body
    assert "# TYPE orya_langfuse_export_errors_total counter" in body
    # A-20: connection-pool gauges (HELP/TYPE always present)
    assert "# TYPE orya_llm_pool_size gauge" in body
    assert "# TYPE orya_llm_pool_hit_rate gauge" in body
    assert "# TYPE orya_llm_pool_unhealthy_total counter" in body
    # P-09: epoch invalidation and prefix-cache reuse
    assert "# TYPE orya_context_epoch_total counter" in body
    assert "# TYPE orya_prompt_cache_hits_total counter" in body
    assert "# TYPE orya_prompt_cache_misses_total counter" in body
    assert "# TYPE orya_prompt_cache_hit_rate gauge" in body
    # P-15: span throughput/latency families (HELP/TYPE always present)
    assert "# TYPE orya_agent_spans_total counter" in body
    assert "# TYPE orya_agent_span_duration_ms_avg gauge" in body
    assert "# TYPE orya_agent_span_duration_ms_max gauge" in body
    # P-16: read-ahead payoff/skip families (HELP/TYPE always present)
    assert "# TYPE orya_prefetch_hit_total counter" in body
    assert "# TYPE orya_prefetch_miss_total counter" in body
    assert "# TYPE orya_prefetch_skip_total counter" in body
    assert "orya_prefetch_hit_total 0" in body
    assert "orya_prefetch_miss_total 0" in body
    # P-19: learn-reuse feedback loop (HELP/TYPE always present)
    assert "# TYPE orya_learn_reuse_rate gauge" in body
    assert "# TYPE orya_learn_patterns_total gauge" in body
    assert "# TYPE orya_learn_reused_total gauge" in body
    assert "# TYPE orya_memory_l0_bytes gauge" in body
    assert "# TYPE orya_memory_l1_bytes gauge" in body
    # P-23: tournament verdict/cost/win-rate families (HELP/TYPE always present)
    assert "# TYPE orya_tournament_total counter" in body
    assert 'orya_tournament_total{verdict="pass"} 0' in body
    assert "# TYPE orya_tournament_cost_usd counter" in body
    assert "# TYPE orya_tournament_win_rate gauge" in body
    assert "# TYPE orya_tournament_replan_total counter" in body
    assert "# TYPE orya_tournament_degraded_total counter" in body
    # P-26: Best-of-N verdict/tie-break families (HELP/TYPE always present)
    assert "# TYPE orya_best_of_n_total counter" in body
    assert 'orya_best_of_n_total{verdict="pass"} 0' in body
    assert "# TYPE orya_best_of_n_tie_break_total counter" in body
    assert "orya_best_of_n_tie_break_total 0" in body
    assert "# TYPE orya_best_of_n_cost_usd counter" in body
    assert "# TYPE orya_best_of_n_win_rate gauge" in body
    # P-28: external MCP per-server counters/gauges (HELP/TYPE always present)
    assert "# TYPE orya_mcp_call_total counter" in body
    assert "# TYPE orya_mcp_tool_count gauge" in body
    assert "# TYPE orya_mcp_server_up gauge" in body
    # P-29: hardening series are always present
    assert "# TYPE orya_mcp_circuit_open gauge" in body
    assert "# TYPE orya_mcp_tool_refresh_total counter" in body
    assert "# TYPE orya_mcp_payload_truncated_total counter" in body
    # P-41: agent-mode turn counter (HELP/TYPE + zero-valued series always)
    assert "# HELP orya_agent_mode_turns_total" in body
    assert "# TYPE orya_agent_mode_turns_total counter" in body
    assert 'orya_agent_mode_turns_total{mode="build"} 0' in body
    assert 'orya_agent_mode_turns_total{mode="plan"} 0' in body
    assert 'orya_agent_mode_turns_total{mode="architect"} 0' in body


def test_metrics_reports_mcp_server_series(client: TestClient):
    """P-28: per-server MCP stats reach the Prometheus exposition."""
    stat = get_mcp_client_factory().stats_for("stub")
    stat.up = True
    stat.tools = 2
    stat.calls["success"] = 3
    stat.circuit_state = "open"
    stat.tool_changes = 4
    stat.payload_truncated = 2

    body = client.get("/metrics").text
    assert 'orya_mcp_server_up{server="stub"} 1' in body
    assert 'orya_mcp_tool_count{server="stub"} 2' in body
    assert 'orya_mcp_call_total{server="stub",status="success"} 3' in body
    assert 'orya_mcp_circuit_open{server="stub"} 1' in body
    assert 'orya_mcp_tool_refresh_total{server="stub"} 4' in body
    assert 'orya_mcp_payload_truncated_total{server="stub"} 2' in body


def test_metrics_reports_best_of_n_counters(client: TestClient):
    """P-26: seeded Best-of-N stats reach Prometheus text."""
    from app.core.workflow.best_of_n_metrics import (
        add_cost,
        count_tie_break,
        count_verdict,
    )

    reset_best_of_n_stats()
    try:
        count_verdict("pass")
        count_tie_break()
        add_cost(0.042)
        body = client.get("/metrics").text
        assert 'orya_best_of_n_total{verdict="pass"} 1' in body
        assert "orya_best_of_n_tie_break_total 1" in body
        assert "orya_best_of_n_cost_usd 0.042" in body
        assert "orya_best_of_n_win_rate 1.0" in body
    finally:
        reset_best_of_n_stats()


def test_metrics_reports_tournament_counters(client: TestClient):
    """P-23: seeded tournament stats reach Prometheus text."""
    from app.core.workflow.tournament_metrics import (
        add_cost,
        count_degrade,
        count_verdict,
        reset_tournament_stats,
    )

    reset_tournament_stats()
    try:
        count_verdict("pass")
        count_verdict("fail")
        count_degrade()
        add_cost(0.123)
        body = client.get("/metrics").text
        assert 'orya_tournament_total{verdict="pass"} 1' in body
        assert 'orya_tournament_total{verdict="fail"} 1' in body
        assert "orya_tournament_cost_usd 0.123" in body
        assert "orya_tournament_win_rate 0.5" in body
        assert "orya_tournament_degraded_total 1" in body
    finally:
        reset_tournament_stats()


def test_metrics_reports_epoch_counters(client: TestClient):
    """P-09: bump counters and the derived hit-rate reach Prometheus text."""
    import asyncio

    from app.core.epoch import get_epoch_manager, reset_epoch_manager

    reset_epoch_manager()
    manager = get_epoch_manager()
    try:
        asyncio.run(manager.ensure("metrics-thread", {"prompt": "v1"}))
        asyncio.run(manager.ensure("metrics-thread", {"prompt": "v2"}))
        manager.record_hit()
        manager.record_miss()

        body = client.get("/metrics").text
        assert 'orya_context_epoch_total{reason="initial"} 1' in body
        assert 'orya_context_epoch_total{reason="prompt_version"} 1' in body
        assert "orya_prompt_cache_hits_total 1" in body
        assert "orya_prompt_cache_misses_total 1" in body
        assert "orya_prompt_cache_hit_rate 0.5000" in body
    finally:
        reset_epoch_manager()


def test_metrics_reports_cost_aware_switches(client: TestClient):
    """A-13: an actual degrade shows up as a labelled switch counter."""
    import asyncio

    from app.core.cost_tracker import MemoryCostStore, set_cost_store
    from app.core.llm.cost_router import (
        CostAwareRouter,
        reset_switch_stats,
    )

    reset_switch_stats()
    store = MemoryCostStore()

    async def _degrade() -> None:
        await store.set_limit("session:m1", 50.0)
        await store.add_spend("session:m1", 40.0)
        router = CostAwareRouter("claude-sonnet-3.5", "claude-haiku-3.5", store=store)
        await router.get_model_for_user("session:m1")

    asyncio.run(_degrade())
    try:
        body = client.get("/metrics").text
        assert (
            'orya_cost_aware_switch_total{from_model="claude-sonnet-3.5",'
            'to_model="claude-haiku-3.5"} 1' in body
        )
    finally:
        set_cost_store(None)
        reset_switch_stats()


def test_metrics_reports_per_tool_counters(client: TestClient):
    _seed_cache(reads=2, misses=1)

    body = client.get("/metrics").text

    assert 'orya_tool_cache_hits_total{tool="read"} 2' in body
    assert 'orya_tool_cache_misses_total{tool="read"} 1' in body


def test_metrics_reports_cost_totals(client: TestClient):
    """A-14: per-model spend accumulated by the seam's cost.* attributes."""
    reset_cost_totals()
    add_cost_total("deepseek-chat", 0.25)
    add_cost_total("deepseek-chat", 0.5)
    add_cost_total("local-model", 0.0)

    body = client.get("/metrics").text

    assert "# HELP orya_llm_cost_usd_total" in body
    assert 'orya_llm_cost_usd_total{model="deepseek-chat"} 0.75' in body
    # unpriced/free models keep a visible zero-valued series
    assert 'orya_llm_cost_usd_total{model="local-model"} 0.0' in body


def test_metrics_cost_totals_empty_state(client: TestClient):
    reset_cost_totals()

    body = client.get("/metrics").text

    assert "# TYPE orya_llm_cost_usd_total counter" in body
    assert "orya_llm_cost_usd_total{" not in body


def test_metrics_accumulates_across_requests(client: TestClient):
    _seed_cache(reads=1, misses=1)
    first = client.get("/metrics").text
    _seed_cache(reads=1, misses=0)
    second = client.get("/metrics").text

    assert 'orya_tool_cache_hits_total{tool="read"} 1' in first
    assert 'orya_tool_cache_hits_total{tool="read"} 2' in second


def test_metrics_reports_p15_span_counters(client: TestClient):
    """P-15: finalized spans reach the throughput/latency Prometheus families."""
    import time

    from app.core.observability.spans import SpanRecord

    start = time.time()
    record_span(
        SpanRecord(
            provider="openai",
            model="gpt-4o",
            trace_id="0" * 32,
            span_id="0" * 16,
            start_time=start,
            end_time=start + 0.1,
            span_type="llm.call",
            status="error",
        )
    )
    record_span(
        SpanRecord(
            provider="openai",
            model="gpt-4o",
            trace_id="0" * 32,
            span_id="1" * 16,
            start_time=start,
            end_time=start + 0.3,
            span_type="llm.call",
            status="ok",
        )
    )

    body = client.get("/metrics").text
    assert 'orya_agent_spans_total{span_type="llm.call",status="error"} 1' in body
    assert 'orya_agent_spans_total{span_type="llm.call",status="ok"} 1' in body
    assert 'orya_agent_span_duration_ms_avg{span_type="llm.call"} 200.000' in body
    assert 'orya_agent_span_duration_ms_max{span_type="llm.call"} 300.000' in body


def test_metrics_reports_agent_mode_turns(client: TestClient):
    """P-41: one turn in plan mode increments the labelled counter + span attr."""
    from app.core.agent import _agent_loop_span
    from app.core.agent_modes import agent_mode_scope
    from app.core.observability.spans import clear_span_buffer, get_span_buffer

    clear_span_buffer()
    clear_span_metrics()
    try:
        with agent_mode_scope("plan"):
            with _agent_loop_span("inspect the repo"):
                pass

        body = client.get("/metrics").text
        assert 'orya_agent_mode_turns_total{mode="plan"} 1' in body
        assert 'orya_agent_mode_turns_total{mode="build"} 0' in body
        spans = [s for s in get_span_buffer() if s.span_type == "agent.loop"]
        assert len(spans) == 1
        assert spans[0].attributes["agent.mode"] == "plan"
    finally:
        clear_span_buffer()
        clear_span_metrics()


def test_cache_stats_endpoint_shape(client: TestClient):
    _seed_cache(reads=1, misses=3)

    response = client.get("/tools/cache-stats")

    assert response.status_code == 200
    data = response.json()
    assert data["backend"] == "MemoryCache"
    assert data["ttl_seconds"] == 300.0
    assert data["tools"]["read"] == {
        "hits": 1,
        "misses": 3,
        "hit_rate": 0.25,
    }


def test_metrics_registered_on_app(client: TestClient):
    from app.main import app

    paths = set(app.openapi()["paths"])
    assert "/metrics" in paths
    assert "/tools/cache-stats" in paths


def test_metrics_reports_rerank_p25_counters(client: TestClient):
    count_skip("identifier_lookup")
    count_skip("identifier_lookup")
    count_skip("short_query")
    count_fallback("lexical")
    record_cache(True)
    record_cache(True)
    record_cache(False)

    body = client.get("/metrics").text
    assert "# TYPE orya_rerank_skip_total counter" in body
    assert "# TYPE orya_rerank_fallback_total counter" in body
    assert "# TYPE orya_rerank_cache_hit_rate gauge" in body
    assert 'orya_rerank_skip_total{reason="identifier_lookup"} 2' in body
    assert 'orya_rerank_skip_total{reason="short_query"} 1' in body
    assert 'orya_rerank_fallback_total{level="lexical"} 1' in body
    assert "orya_rerank_cache_hit_rate 0.6667" in body
