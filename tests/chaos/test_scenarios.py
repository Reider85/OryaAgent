"""Chaos postconditions (P-12): four fault scenarios with silent degradation.

Every scenario is deterministic and runs in-process — no docker kills, no
provider keys, no live Redis/PostgreSQL. The only production code touched is
the fault-injection hook at the existing resilience seam; recovery is the
fallback that already ships (grep message / MemorySaver / retry+budget /
cache miss).
"""

from __future__ import annotations

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

import app.db as db
from app.api import health as health_module
from app.core import agent as agent_module
from app.core import chaos
from app.core.cache import CacheWrapper, build_cache_key, get_cache_stats, set_cache
from app.core.config import clear_settings_cache
from app.core.cost_tracker import MemoryCostStore, set_cost_store
from app.core.graph import build_graph
from app.core.llm.cost_router import resolve_turn_model
from app.core.mcp_config import get_fallback_config
from app.core.observability.spans import get_span_buffer
from app.core.oriahs_client import ORIAHS_FALLBACK_MESSAGE, OriaHSClient, OriaHSHealth
from tests.chaos._fakes import FakePool, FakeRedis, ScriptedModel

_FAULTS = tuple(fault.value for fault in chaos.ChaosFault)


def _assert_postcondition(fault: str, *, recorded: int) -> None:
    """One CI postcondition: the fault fired and left a span behind."""
    stats = chaos.stats()
    assert stats[fault] == recorded, f"{fault}: expected {recorded} injections"
    assert any(
        span.span_type == "chaos.injection"
        and span.attributes.get("chaos.fault") == fault
        for span in get_span_buffer()
    ), f"{fault}: no chaos.injection span"


async def test_oriahs_down_falls_back_to_grep(client: httpx.Client, monkeypatch):
    """Kill OriaHS: degraded readiness + fallback message, never a tool crash."""
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
        base_url="http://oriahs.test",
    )
    backend = OriaHSClient(
        base_url="http://oriahs.test",
        tenant_id="tenant-1",
        http_client=http,
        max_retries=1,
    )
    async with http:
        with chaos.chaos_scope(chaos.ChaosFault.ORIAHS_DOWN):
            health = await backend.health()
            assert health.ok is False
            assert "chaos" in (health.error or "")
            with pytest.raises(httpx.HTTPError, match=ORIAHS_FALLBACK_MESSAGE):
                await backend.search("needle")

    assert get_fallback_config()["fallback_to_grep"] is True
    _assert_postcondition("oriahs_down", recorded=2)

    class _DownBackend:
        async def health(self) -> OriaHSHealth:
            return OriaHSHealth(ok=False, status="unavailable", error="chaos")

    class _UpFacade:
        async def health_check(self) -> bool:
            return True

    monkeypatch.setattr(health_module, "get_oriahs_client", lambda: _DownBackend())
    monkeypatch.setattr(health_module, "get_mcp_client", lambda: _UpFacade())
    response = client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["fallback"] == ORIAHS_FALLBACK_MESSAGE


async def test_postgres_down_degrades_checkpointer_then_recovers(monkeypatch):
    """Kill PostgreSQL for one call: MemorySaver now, real pool afterwards."""
    with chaos.chaos_scope(chaos.ChaosFault.POSTGRES_DOWN, count=1):
        checkpointer, degraded = await agent_module.resolve_checkpointer()
    assert degraded is True
    assert isinstance(checkpointer, MemorySaver)
    assert chaos.active_faults() == ()
    _assert_postcondition("postgres_down", recorded=1)

    sentinel = object()

    async def fake_checkpointer(*, setup: bool = True) -> object:
        return sentinel

    monkeypatch.setattr(agent_module, "get_checkpointer", fake_checkpointer)
    recovered, degraded = await agent_module.resolve_checkpointer()
    assert recovered is sentinel
    assert degraded is False

    pools: list[FakePool] = []

    async def fake_create_pool(**kwargs: object) -> FakePool:
        pool = FakePool()
        pools.append(pool)
        return pool

    monkeypatch.setattr(db.asyncpg, "create_pool", fake_create_pool)
    with chaos.chaos_scope(chaos.ChaosFault.POSTGRES_DOWN, count=1):
        with pytest.raises(OSError, match="chaos: postgres down"):
            await db.get_asyncpg_pool()
    reconnected = await db.get_asyncpg_pool()
    assert reconnected._pool is pools[0]
    assert chaos.stats()["postgres_down"] == 2


async def test_llm_delay_is_absorbed_by_retry_and_budget(monkeypatch):
    """Delay the provider: retries succeed, the budget still degrades quietly."""
    monkeypatch.setenv("ORYA_LLM_RETRY_ATTEMPTS", "2")
    monkeypatch.setenv("ORYA_LLM_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("ORYA_COST_ROUTER_ENABLED", "true")
    clear_settings_cache()

    model = ScriptedModel(
        ValueError("provider timeout"),
        AIMessage(content="ok after chaos delay"),
    )
    graph = build_graph([], model, None, None)
    with chaos.chaos_scope(chaos.ChaosFault.LLM_DELAY, count=2, delay_seconds=0.001):
        result = await graph.ainvoke({"messages": [HumanMessage("hi")]})

    assert result["messages"][-1].content == "ok after chaos delay"
    assert model.calls == 2
    _assert_postcondition("llm_delay", recorded=2)
    assert not any(span.status == "error" for span in get_span_buffer())

    store = MemoryCostStore()
    await store.set_limit("chaos-user", 1.0)
    await store.add_spend("chaos-user", 0.95)
    set_cost_store(store)
    selection = await resolve_turn_model("chaos-user", "primary")
    assert selection.degraded is True
    assert selection.blocked is False


async def test_redis_full_is_treated_as_a_cache_miss():
    """A full Redis is a miss and a skipped write — never a tool exception."""
    wrapper = CacheWrapper(FakeRedis())
    set_cache(wrapper)
    key = build_cache_key("read", {"path": "a.py"}, mtime_ns=1)

    with chaos.chaos_scope(chaos.ChaosFault.REDIS_FULL, count=2):
        assert await wrapper.get(key) is None
        await wrapper.set(key, "stale", path="a.py")
    _assert_postcondition("redis_full", recorded=2)

    stats = get_cache_stats()
    assert stats["backend"] == "CacheWrapper"
    assert stats["tools"]["read"]["misses"] >= 1

    await wrapper.set(key, "fresh", path="a.py")
    assert await wrapper.get(key) == "fresh"


def test_chaos_metrics_expose_all_four_faults(client: httpx.Client):
    """The CI gate can scrape the injection counter through /metrics."""
    response = client.get("/metrics")
    assert response.status_code == 200
    text = response.text
    assert "# TYPE orya_chaos_injection_total counter" in text
    for fault in _FAULTS:
        assert f'orya_chaos_injection_total{{fault="{fault}"}} 0' in text
