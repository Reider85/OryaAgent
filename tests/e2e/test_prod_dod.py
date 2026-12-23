"""E2E (P-14): extended PROD DoD — сквозной прогон P-00..P-17 + forward-ready checks.

Extended-проверки из BACKLOG5 (P-16 speculative, P-17 streaming partial) и
power-features v7 (P-20..P-26): P-17 активна, остальные присутствуют, но
пропускаются до появления соответствующих модулей. Ни PostgreSQL, ни Redis,
ни LLM-ключи не нужны.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import MemorySaver

from app.api import sessions as api_sessions
from app.core.cache import MemoryCache, set_cache
from app.core.config import Settings, clear_settings_cache
from app.core.cost_tracker import set_cost_identity
from app.core.graph import build_graph
from app.core.tools import get_tools

_REPO_ROOT = Path(__file__).resolve().parents[2]

_MANAGED_ENV_VARS = frozenset(
    {"DATABASE_URL", "REDIS_URL", "LOG_LEVEL", "CORS_ORIGINS"}
)

_MIGRATION = {
    "dod_migration": {
        "old_model": "claude-sonnet-3.5",
        "new_model": "claude-sonnet-3.7",
        "old_provider": "anthropic",
        "new_provider": "anthropic",
        "sticky_salt": "salt",
        "phase_pct": 100,
        "status": "active",
        "config": {"min_samples": 2, "error_rate_delta": 0.05, "cost_ratio": 10.0},
    }
}


def _module_available(module: str, symbol: str | None = None) -> bool:
    """Fail-closed feature probe used by the forward-ready DoD checks."""
    try:
        loaded = importlib.import_module(module)
    except ImportError:
        return False
    return symbol is None or hasattr(loaded, symbol)


def _p19_dataset() -> list[dict[str, Any]]:
    """Read the synthetic learn-quality dataset (P-19), fail-closed."""
    path = _REPO_ROOT / "eval" / "datasets" / "agent_learn_quality.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError):
        return []


def _sse_frames(text: str) -> list[tuple[str, Any]]:
    """Parse an SSE body into ``(event, data)`` frames."""
    frames: list[tuple[str, Any]] = []
    event, data = "message", []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if line == "":
            if data:
                frames.append((event, json.loads("\n".join(data))))
            event, data = "message", []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        frames.append((event, json.loads("\n".join(data))))
    return frames


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """No inherited env, no repo .env, no process-global PROD state."""
    for name in list(os.environ):
        if (
            name.startswith(("ORYA_", "AUTH_", "RATE_LIMIT_"))
            or name in _MANAGED_ENV_VARS
        ):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))

    from app.core.chaos import reset_harness
    from app.core.epoch import reset_epoch_manager, reset_epoch_stats
    from app.core.experiments import reset_experiment_stats
    from app.core.llm_migration import reset_migration_state
    from app.core.observability.spans import clear_span_buffer
    from app.core.shadow_traffic import reset_shadow_stats
    from app.core.tenants import set_current_tenant

    clear_settings_cache()
    clear_span_buffer()
    reset_experiment_stats()
    reset_epoch_stats()
    reset_epoch_manager()
    reset_migration_state()
    reset_shadow_stats()
    reset_harness()
    set_cache(MemoryCache())
    set_cost_identity(None)
    set_current_tenant(None)
    yield
    clear_settings_cache()
    clear_span_buffer()
    reset_experiment_stats()
    reset_epoch_stats()
    reset_epoch_manager()
    reset_migration_state()
    reset_shadow_stats()
    reset_harness()
    set_cache(None)
    set_cost_identity(None)
    set_current_tenant(None)


@pytest.fixture
def scripted_api(monkeypatch: pytest.MonkeyPatch):
    """Install no-DB seam for a scripted turn; ``install(tools, model)``."""
    state: dict[str, Any] = {"checkpointer": MemorySaver(), "tools": [], "model": None}

    async def _resolve():
        return state["checkpointer"], True

    def _build(thread_id, checkpointer, *, model=None, provider=None, policy=None):
        return build_graph(
            state["tools"], state["model"], state["checkpointer"], policy
        )

    async def _noop(*args, **kwargs):
        return None

    async def _session(session_id, *args, **kwargs):
        return {"session_id": session_id, "status": "active"}

    monkeypatch.setattr(api_sessions, "resolve_checkpointer", _resolve)
    monkeypatch.setattr(api_sessions, "build_session_graph", _build)
    monkeypatch.setattr(api_sessions, "ensure_session", _noop)
    monkeypatch.setattr(api_sessions, "log_message", _noop)
    monkeypatch.setattr(api_sessions, "get_session", _session)

    def install(tools: list, model: BaseChatModel) -> None:
        state["tools"] = tools
        state["model"] = model

    return install


class _ScriptedModel(BaseChatModel):
    """Calls one tool on the first turn, then answers normally."""

    tool_name: str = "_echo"
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "orya-prod-dod"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls += 1
        if self.calls == 1:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": self.tool_name,
                        "args": {},
                        "id": "dod-call-1",
                        "type": "tool_call",
                    }
                ],
            )
        else:
            message = AIMessage(content="done")
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        result = self._generate(messages, stop=stop, run_manager=run_manager)
        message = result.generations[0].message
        if message.tool_calls:
            call = message.tool_calls[0]
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "name": call["name"],
                            "args": json.dumps(call["args"]),
                            "id": call["id"],
                            "index": 0,
                            "type": "tool_call_chunk",
                        }
                    ],
                )
            )
        else:
            yield ChatGenerationChunk(message=AIMessageChunk(content=message.content))


class _FakeRunner:
    """Stand-in for pg_dump/pg_restore subprocesses (P-13)."""

    def __call__(self, argv: list[str], *, env=None) -> bytes:
        if argv[0].endswith("pg_dump"):
            Path(argv[argv.index("--file") + 1]).write_bytes(b"PGDMP")
        if argv[0].endswith("pg_restore") and "--list" in argv:
            return b"TABLE public sessions\n"
        return b""


# --- DoD 1: P-00 — OriaHS bootstrap / readiness -------------------------------


def test_dod_health_readiness(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P-00: liveness and both structured readiness branches."""
    import app.api.health as health_module
    from app.core.oriahs_client import ORIAHS_FALLBACK_MESSAGE

    assert client.get("/health").json()["status"] == "ok"

    monkeypatch.setattr(
        health_module,
        "get_mcp_client",
        lambda: SimpleNamespace(health_check=AsyncMock(return_value=True)),
    )
    monkeypatch.setenv("ORYA_ORIAHS_ENABLED", "false")
    clear_settings_cache()
    body = client.get("/health/ready").json()
    assert body["status"] == "ready"
    assert body["checks"]["oriahs"]["status"] == "disabled"
    assert body["checks"]["oriahs_mcp"]["ok"] is True
    assert body["fallback"] is None

    monkeypatch.setenv("ORYA_ORIAHS_ENABLED", "true")
    clear_settings_cache()
    backend = SimpleNamespace(
        ok=False, status="down", latency_ms=1.0, error="boom", checks={}
    )
    monkeypatch.setattr(
        health_module,
        "get_oriahs_client",
        lambda: SimpleNamespace(health=AsyncMock(return_value=backend)),
    )
    response = client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["oriahs"]["ok"] is False
    assert body["fallback"] == ORIAHS_FALLBACK_MESSAGE


# --- DoD 2: P-01..P-05 — tool registry, SSE and long-tool progress ------------


def test_dod_orihs_registry_and_streaming_progress(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, scripted_api
) -> None:
    """P-01..P-05: registry order + tool_progress frames, no error on degrade."""
    from app.tools.reindex_codebase import reindex_codebase

    names = [item.name for item in get_tools()]
    assert names[:6] == ["read", "write", "edit", "bash", "grep", "glob"]
    assert {
        "oriahs_search",
        "oriahs_index",
        "oriahs_health",
        "code_chunker",
        "oriahs_wait_index",
        "oriahs_delete",
        "reindex_codebase",
    } <= set(names)

    module = importlib.import_module("app.tools.reindex_codebase")
    monkeypatch.setattr(
        module,
        "_collect_files",
        lambda root, depth, full: ([Path("a.py")], [], "deadbeef"),
    )
    monkeypatch.setattr(module, "_index_file", AsyncMock(return_value=[]))
    mcp_client = AsyncMock()
    mcp_client.health_check = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "get_mcp_client", lambda: mcp_client)
    monkeypatch.setattr(module, "load_state", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "save_state", AsyncMock())
    monkeypatch.setattr(module, "clear_state", AsyncMock())

    scripted_api([reindex_codebase], _ScriptedModel(tool_name="reindex_codebase"))
    response = client.post(
        "/sessions/dod-progress/messages",
        params={"stream": "true"},
        json={"content": "reindex the repo"},
    )
    assert response.status_code == 200
    frames = _sse_frames(response.text)
    kinds = [kind for kind, _ in frames]
    assert (
        kinds.index("tool_start")
        < kinds.index("tool_progress")
        < kinds.index("tool_end")
        < kinds.index("done")
    )
    assert "error" not in kinds
    progress = [data for kind, data in frames if kind == "tool_progress"]
    assert progress[0]["tool"] == "reindex_codebase"
    assert progress[-1]["partial"] is False
    assert frames[-1][0] == "done"
    assert frames[-1][1]["status"] == "ok"


# --- DoD 3: P-06 — tenant isolation -------------------------------------------


async def test_dod_tenant_isolation(client: TestClient, monkeypatch) -> None:
    """P-06: ContextVar nesting and a rejected tenant header."""
    from app.core.tenants import TenantPolicy, get_current_tenant, with_current_tenant

    tenant_a = "11111111-1111-1111-1111-111111111111"
    tenant_b = "22222222-2222-2222-2222-222222222222"
    with with_current_tenant(tenant_a):
        assert get_current_tenant() == tenant_a
        with with_current_tenant(tenant_b):
            assert get_current_tenant() == tenant_b
        assert get_current_tenant() == tenant_a

    policy = TenantPolicy.from_mapping(
        tenant_a, {"daily_budget_usd": 1.25, "allowed_models": ["small"]}
    )
    assert policy.tenant_id == tenant_a
    assert policy.daily_budget_usd == 1.25
    assert policy.allowed_models == ("small",)

    monkeypatch.setenv("ORYA_RLS_ENABLED", "true")
    clear_settings_cache()
    response = client.get("/health", headers={"X-Tenant-ID": "not-a-uuid"})
    assert response.status_code == 400
    assert response.json()["detail"] == "invalid X-Tenant-ID"
    monkeypatch.setenv("ORYA_RLS_ENABLED", "false")
    clear_settings_cache()


# --- DoD 4: P-07 — sticky A/B --------------------------------------------------


async def test_dod_ab_framework(monkeypatch: pytest.MonkeyPatch) -> None:
    """P-07: sticky assignment and outcome accounting without PostgreSQL."""
    from app.core.experiments import assign, get_experiment_stats, record_event

    config = {
        "dod_experiment": {
            "name": "DoD experiment",
            "sticky_salt": "salty",
            "variants": [
                {"name": "a", "weight": 0.5},
                {"name": "b", "weight": 0.5, "prompt_version": "v2"},
            ],
        }
    }
    monkeypatch.setenv("ORYA_EXPERIMENTS_ENABLED", "true")
    monkeypatch.setenv("ORYA_EXPERIMENTS_CONFIG", json.dumps(config))
    clear_settings_cache()

    first = await assign("dod_experiment", "user:alice")
    second = await assign("dod_experiment", "user:alice")
    assert first is not None and second is not None
    assert first.variant.name == second.variant.name
    await record_event(
        session_id="dod-s", assignment=first, success=True, cost_usd=0.01, steps=2
    )
    stats = get_experiment_stats()
    assert sum(stats["assignments"].values()) == 2
    assert sum(stats["outcomes"].values()) == 1


# --- DoD 5: P-08 — sandbox -----------------------------------------------------


def test_dod_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """P-08: fail-closed default and egress-limited argv construction."""
    from app.tools import sandbox
    from app.tools.sandbox import (
        SandboxSpec,
        build_sandbox_argv,
        egress_env,
        get_sandbox_spec,
    )

    monkeypatch.setattr(sandbox, "_with_systemd_limits", lambda argv, spec: argv)

    assert get_sandbox_spec() is None
    spec = SandboxSpec(
        workspace=Path("/workspace"),
        temp_dir=Path("/workspace/.tmp"),
        capability="bwrap",
    )
    argv = build_sandbox_argv(["/bin/bash", "-lc", "echo hi"], Path("/workspace"), spec)
    assert argv[0] == "bwrap"
    assert "--unshare-net" in argv
    assert egress_env(spec)["HTTP_PROXY"] == "http://127.0.0.1:9"


# --- DoD 6: P-09 — Context Epoch ----------------------------------------------


async def test_dod_context_epoch() -> None:
    """P-09: stable-prefix cache hit, then an explicit prompt-version bump."""
    from app.core.epoch import prepare_turn_epoch

    first = await prepare_turn_epoch(thread_id="dod-epoch", tools=[])
    assert first.cache_hit is False
    assert first.epoch.generation == 1

    second = await prepare_turn_epoch(thread_id="dod-epoch", tools=[])
    assert second.cache_hit is True

    bumped = await prepare_turn_epoch(
        thread_id="dod-epoch", tools=[], prompt_version="v2"
    )
    assert bumped.epoch.generation == 2
    assert bumped.epoch.reason == "prompt_version"


# --- DoD 7: P-10 — LLM migration ----------------------------------------------


async def test_dod_llm_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    """P-10: sticky canary, deterministic bucket, rollback — no DB needed."""
    from app.core.llm_migration import (
        bucket_for,
        get_migration,
        get_migration_stats,
        resolve_migration,
        rollback_migration,
    )

    monkeypatch.setenv("ORYA_LLM_MIGRATION_ENABLED", "true")
    monkeypatch.setenv("ORYA_LLM_MIGRATION_CONFIG", json.dumps(_MIGRATION))
    clear_settings_cache()

    selection = await resolve_migration(
        "claude-sonnet-3.5", "anthropic", sticky_key="user:alice", session_id="dod-s"
    )
    assert selection.in_canary is True
    assert selection.model == "claude-sonnet-3.7"

    spec = await get_migration("dod_migration")
    assert spec is not None
    assert bucket_for(spec, "user:alice") == bucket_for(spec, "user:alice")

    await rollback_migration("dod_migration")
    assert sum(get_migration_stats()["rollbacks"].values()) >= 1


# --- DoD 8: P-11 — shadow traffic ---------------------------------------------


async def test_dod_shadow_traffic(monkeypatch: pytest.MonkeyPatch) -> None:
    """P-11: kill-switch no-op, then an isolated shadow plan."""
    import app.core.shadow_traffic as shadow_module
    from app.core.experiments import Assignment, Experiment, Variant
    from app.core.shadow_traffic import plan_shadow, schedule_shadow

    assignment = Assignment(
        experiment_id="dod", variant=Variant(name="a"), sticky_key_hash="deadbeef"
    )
    assert (
        schedule_shadow(session_id="s", user_input="hi", assignment=assignment) is None
    )

    monkeypatch.setenv("ORYA_SHADOW_TRAFFIC_ENABLED", "true")
    clear_settings_cache()
    experiment = Experiment(
        experiment_id="dod",
        variants=(
            Variant(name="a", weight=0.5),
            Variant(name="b", weight=0.5, prompt_version="v2"),
        ),
    )

    async def _experiment(_: str) -> Experiment:
        return experiment

    monkeypatch.setattr(shadow_module, "get_experiment", _experiment)
    plan = await plan_shadow(assignment, turn_id="dod-turn", primary_model="primary")
    assert plan is not None
    assert plan.shadow_variant == "b"
    assert plan.prompt_version == "v2"
    assert plan.degraded_reason == ""


# --- DoD 9: P-12 — chaos engineering ------------------------------------------


def test_dod_chaos_postconditions(monkeypatch: pytest.MonkeyPatch) -> None:
    """P-12: all four faults inject once and scopes restore state."""
    from app.core import chaos

    monkeypatch.setenv("ORYA_CHAOS_ENABLED", "true")
    clear_settings_cache()
    for fault in chaos.ChaosFault:
        chaos.activate(fault, count=1)
        with pytest.raises(RuntimeError, match="dod"):
            chaos.maybe_fail(fault, RuntimeError, f"dod {fault.value}")
    assert all(chaos.stats()[fault.value] == 1 for fault in chaos.ChaosFault)

    chaos.clear()
    with chaos.chaos_scope(chaos.ChaosFault.REDIS_FULL):
        assert "redis_full" in chaos.active_faults()
    assert "redis_full" not in chaos.active_faults()


# --- DoD 10: P-13 — backup & DR ------------------------------------------------


def test_dod_backup_dr_roundtrip(tmp_path: Path) -> None:
    """P-13: create → verify → staged restore of L0/L1 state."""
    from app.core import backup

    memory = tmp_path / "memory"
    memory.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (memory / "PROJECT.md").write_text("live project", encoding="utf-8")
    (sessions / "s1.jsonl").write_text("{}\n", encoding="utf-8")
    l1 = tmp_path / "memory_l1.db"
    l1.write_bytes(b"sqlite")
    settings = Settings(
        _env_file=None,
        backup_dir=tmp_path / "backups",
        backup_enabled=True,
        memory_dir=memory,
        sessions_dir=sessions,
        backup_memory_l1_db=l1,
        database_url="postgresql://u:p@localhost/db",
    )

    runner = _FakeRunner()
    created = backup.create_backup(settings=settings, runner=runner)
    assert backup.verify_backup(created.id, settings=settings, runner=runner).ok
    staged = backup.restore_backup(created.id, settings=settings, runner=runner)
    assert staged.ok and not staged.applied

    (memory / "PROJECT.md").write_text("overwritten", encoding="utf-8")
    applied = backup.restore_backup(
        created.id, settings=settings, runner=runner, force=True
    )
    assert applied.ok and applied.applied
    assert (memory / "PROJECT.md").read_text(encoding="utf-8") == "live project"


# --- DoD 11: /metrics contract -------------------------------------------------


def test_dod_prod_metrics_declared(client: TestClient) -> None:
    """P-07..P-13: every PROD metric family is exposed (HELP/TYPE always on)."""
    body = client.get("/metrics").text
    families = {
        line.split()[2] for line in body.splitlines() if line.startswith("# HELP ")
    }
    expected = {
        "orya_experiment_assignment_total",
        "orya_experiment_outcome_total",
        "orya_experiment_cost_usd",
        "orya_experiment_feedback_total",
        "orya_context_epoch_total",
        "orya_prompt_cache_hits_total",
        "orya_prompt_cache_misses_total",
        "orya_prompt_cache_hit_rate",
        "orya_llm_migration_assignment_total",
        "orya_llm_migration_outcome_total",
        "orya_llm_migration_rollback_total",
        "orya_llm_migration_phase",
        "orya_shadow_runs_total",
        "orya_shadow_degraded_total",
        "orya_shadow_cost_usd",
        "orya_shadow_duration_ms",
        "orya_shadow_event_log_failures_total",
        "orya_chaos_injection_total",
        "orya_backup_create_total",
        "orya_backup_verify_total",
        "orya_backup_restore_total",
        "orya_backup_prune_total",
        "orya_backup_archive_total",
        "orya_backup_failure_total",
        "orya_backup_bytes_written",
        "orya_backup_last_success_timestamp_seconds",
    }
    assert expected <= families


# --- DoD 12: P-16 — speculative prefetcher (forward-ready) --------------------


@pytest.mark.skipif(
    not _module_available("app.core.prefetch", "SpeculativePrefetcher"),
    reason="P-16 speculative prefetcher is not implemented yet",
)
def test_dod_speculative_prefetch(client: TestClient) -> None:
    """P-16: prefetch counters exist; only ``read`` is ever pre-fetched."""
    from app.core.prefetch import SpeculativePrefetcher  # noqa: F401

    body = client.get("/metrics").text
    assert "orya_prefetch_hit_total" in body
    assert "orya_prefetch_miss_total" in body


# --- DoD 13: P-17 — streaming partial results --------------------------------


def test_dod_streaming_partial_results(client: TestClient) -> None:
    """P-17: the SSE transport exposes an explicit partial/final label."""
    from app.api.sessions import StreamingMode  # noqa: F401
    from app.core.streaming_partial import PartialLabel

    schema = client.get("/openapi.json").json()
    assert "partial_results" in json.dumps(schema)
    assert {mode.value for mode in StreamingMode} == {"partial", "final"}
    assert PartialLabel.PARTIAL.value == "partial"
    assert PartialLabel.FINAL.value == "final"


# --- DoD 14: P-18/P-19 and v7 power-features (forward-ready) ------------------


@pytest.mark.parametrize(
    "ticket,check,expected",
    [
        (
            "P-18",
            lambda: _module_available("app.tools.memory", "memory_search"),
            lambda: "memory_search" in [item.name for item in get_tools()],
        ),
        (
            "P-19",
            lambda: _module_available("eval.nightly_agent_learn_eval", "main"),
            lambda: (
                len(_p19_dataset()) == 20
                and (
                    _REPO_ROOT
                    / "grafana/provisioning/dashboards/orya_memory_health.json"
                ).is_file()
            ),
        ),
    ],
    ids=["P-18-memory-search", "P-19-offline-eval"],
)
def test_dod_v6_forward_features(ticket: str, check, expected) -> None:
    """P-18/P-19: activate once the v6 memory/tracing tickets land."""
    if not check():
        pytest.skip(f"{ticket} is not implemented yet")
    assert expected()


_V7_FEATURES = (
    ("P-20-batch", "app.batch.runner", "BatchRunner", "orya_batch_run_total"),
    (
        "P-21-symbolic",
        "app.core.workflow.symbolic_classifier",
        "SymbolicClassifier",
        "orya_symbolic_shortcut_usage",
    ),
    (
        "P-22-predictive",
        "app.core.workflow.predictive_planner",
        "PredictivePlanner",
        "orya_predictive_planner_miss_total",
    ),
    (
        "P-23-tournament",
        "app.core.workflow.tournament",
        "TournamentExecutor",
        "orya_tournament_total",
    ),
    (
        "P-24-concurrent-tester",
        "app.core.workflow.partial_diff_parser",
        "parse_partial_diff",
        "orya_tri_model_early_abort_total",
    ),
    (
        "P-25-rerank",
        "app.core.retrieval.rerank_policy",
        "RerankPolicy",
        "orya_rerank_skip_total",
    ),
    (
        "P-26-best-of-n",
        "app.core.workflow.best_of_n",
        "BestOfNExecutor",
        "orya_best_of_n_total",
    ),
)


@pytest.mark.parametrize(
    "ticket,module,symbol,metric",
    _V7_FEATURES,
    ids=[item[0] for item in _V7_FEATURES],
)
def test_dod_v7_power_features(
    client: TestClient, ticket: str, module: str, symbol: str, metric: str
) -> None:
    """P-20..P-26: assert the declared metric once each feature becomes real."""
    if not _module_available(module, symbol):
        pytest.skip(f"{ticket} is not implemented yet")
    assert metric in client.get("/metrics").text


def test_dod_p32_lsp_metrics_declared(client: TestClient) -> None:
    """P-32: LSP tool/lifecycle metric families are always on /metrics."""
    body = client.get("/metrics").text
    for metric in (
        "orya_lsp_tool_total",
        "orya_lsp_server_uptime_seconds",
        "orya_lsp_language_disabled",
    ):
        assert f"# HELP {metric} " in body
