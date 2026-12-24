"""Metrics API (M-21/M-22): /metrics (Prometheus text) + /tools/cache-stats.

Exposes the per-tool cache hit/miss counters of the active backend
(``app.core.cache``): the hand-rolled Prometheus exposition carries
``orya_tool_cache_hits_total{tool}`` / ``orya_tool_cache_misses_total{tool}``
(BACKLOG5 M-21 AC, ARCHITECT5 9.1) without a prometheus-client
dependency - the formal Prometheus/Grafana setup (hit-rate gauge, daily
``cache_stats`` aggregation) is the separate A-15 ticket. Counters are
process-local for both backends; the Redis mirror keys
``orya:cache_stats:{date}:{tool}`` exist for cross-process tooling.

M-22 adds ``orya_prompt_injection_warnings_total{source,pattern}`` —
the injection-detection counter of ``app.core.security``
(BACKLOG5 M-22 AC), fed by read/bash/grep/user-input detections.
A-13 adds ``orya_cost_aware_switch_total{from_model,to_model}`` — the
CostAwareRouter's model-degrade counter (BACKLOG5 A-13 AC), incremented
once per turn the budget actually forces a different model.
A-14 adds ``orya_llm_cost_usd_total{model}`` — the per-model USD spend
accumulated by the LLM seam's ``cost.*`` span attributes (PROMPT_ALPHA
A-14), counting every priced call regardless of the budget identity.
A-15 adds ``orya_langfuse_export_spans_total`` /
``orya_langfuse_export_errors_total`` — delivered/dropped counters of
the Langfuse OTLP exporter (``app.core.observability.langfuse``).
A-20 adds ``orya_llm_pool_size`` / ``orya_llm_pool_hit_rate`` /
``orya_llm_pool_unhealthy_total`` — the keepalive connection pool of the
LLM seam (``app.core.llm.connection_pool``): current clients per
provider, cumulative reuse ratio and killed-connection counter.
P-07 adds ``orya_experiment_assignment_total`` / ``orya_experiment_outcome_total`` /
``orya_experiment_cost_usd`` / ``orya_experiment_feedback_total`` — sticky A/B
assignment and per-variant outcome counters from ``app.core.experiments``.
P-09 adds ``orya_context_epoch_total{reason}`` / ``orya_prompt_cache_hits_total`` /
``orya_prompt_cache_misses_total`` / ``orya_prompt_cache_hit_rate`` — epoch bumps
and stable-prefix cache reuse from ``app.core.epoch``.
P-10 adds ``orya_llm_migration_assignment_total`` / ``orya_llm_migration_outcome_total`` /
``orya_llm_migration_rollback_total`` / ``orya_llm_migration_phase`` — sticky
canary assignment, scored outcomes, rollbacks and the active ramp from
``app.core.llm_migration``.
P-11 adds ``orya_shadow_runs_total`` / ``orya_shadow_degraded_total`` /
``orya_shadow_duration_ms`` / ``orya_shadow_cost_usd`` /
``orya_shadow_event_log_failures_total`` from ``app.core.shadow_traffic``.
P-12 adds ``orya_chaos_injection_total{fault}`` from ``app.core.chaos`` —
deliberate fault injections for the weekly postcondition gate.
P-13 adds ``orya_backup_*`` counters/gauges from ``app.core.backup`` —
logical dumps, verification, restores, pruning and S3 archive uploads.
P-15 adds ``orya_agent_spans_total{span_type,status}`` and
``orya_agent_span_duration_ms_avg/max{span_type}`` from the finalized-span
aggregator (``app.core.observability.span_metrics``) — the throughput,
latency and error-rate sources of the Grafana dashboards.
P-16 adds ``orya_prefetch_hit_total`` / ``orya_prefetch_miss_total`` /
``orya_prefetch_skip_total{reason}`` from the speculative read-ahead
prefetcher (``app.core.prefetch``) — cache payoff and silent skips.
P-19 adds ``orya_learn_reuse_rate`` / ``orya_learn_patterns_total`` /
``orya_learn_reused_total`` from the nightly ``/learn`` offline-eval snapshot
(``app.core.memory.learn_eval``) — the pattern-reuse feedback loop.
B-25 adds ``orya_tri_model_verdict{verdict}`` / ``orya_tri_model_replan_total``
from the compiled plan → execute → test graph (``app.core.workflow.metrics``).
P-20 adds ``orya_batch_run_total{status}`` / ``orya_batch_run_duration_ms`` /
``orya_batch_pass_rate`` from the built-in benchmark runner (``app.batch``).
P-21 adds ``orya_symbolic_shortcut_usage`` / ``orya_symbolic_shortcut_fallback_total``
from the deterministic-intent classifier (``app.core.workflow.symbolic_metrics``).
P-22 adds ``orya_predictive_planner_accuracy`` / ``orya_predictive_planner_miss_total``
and ``orya_dfc_heat_hit_rate`` from the background planner and Heat Cache.
P-23 adds ``orya_tournament_total{verdict}`` / ``orya_tournament_cost_usd`` /
``orya_tournament_win_rate`` / ``orya_tournament_replan_total`` /
``orya_tournament_degraded_total`` from the parallel-executor tournament
(``app.core.workflow.tournament_metrics``).
P-25 adds ``orya_rerank_skip_total{reason}`` / ``orya_rerank_fallback_total{level}`` /
``orya_rerank_cache_hit_rate`` from the policy-driven rerank skip + fallback
chain (``app.core.retrieval.rerank_metrics``).
P-26 adds ``orya_best_of_n_total{verdict}`` / ``orya_best_of_n_tie_break_total`` /
``orya_best_of_n_cost_usd`` / ``orya_best_of_n_win_rate`` from the low-budget
deterministic Best-of-N fan-out (``app.core.workflow.best_of_n_metrics``).
P-28 adds ``orya_mcp_call_total{server,status}`` / ``orya_mcp_tool_count{server}`` /
``orya_mcp_server_up{server}`` from the external MCP client factory
(``app.mcp.mcp_client_v2``): per-server call throughput, discovered tools and
degrade state.
P-30 adds ``orya_acp_session_total`` / ``orya_acp_message_chunks_total`` /
``orya_acp_permission_total{decision}`` from the Agent Client Protocol server
(``app.acp.metrics``): editor sessions, streamed chunks and permission decisions.
P-32 adds ``orya_lsp_tool_total{tool,language,status}`` /
``orya_lsp_server_uptime_seconds{language}`` /
``orya_lsp_language_disabled{language}`` from the LSP registry and tool seam
(``app.core.lsp.metrics``): tool outcomes, live server uptime and PATH-based
degrade detection.
P-41 adds ``orya_agent_mode_turns_total{mode}`` — turns by persistent agent
mode (``build`` / ``plan`` / ``architect``) from
``app.core.observability.span_metrics``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response

from app.acp.metrics import get_acp_stats
from app.batch.metrics import get_batch_stats
from app.core.agent_modes import AGENT_MODES
from app.core.backup import get_backup_stats
from app.core.cache import get_cache_stats
from app.core.chaos import stats as get_chaos_stats
from app.core.cost_tracker import get_cost_totals
from app.core.epoch import get_epoch_stats
from app.core.experiments import get_experiment_stats
from app.core.llm.connection_pool import get_pool_stats
from app.core.llm.cost_router import get_switch_stats
from app.core.llm_migration import get_migration_stats
from app.core.lsp.metrics import get_lsp_stats
from app.core.memory.learn_eval import get_learn_eval_report
from app.core.observability.langfuse import get_export_stats
from app.core.observability.span_metrics import (
    get_agent_mode_turn_stats,
    get_span_metrics,
)
from app.core.prefetch import get_prefetch_stats
from app.core.retrieval.rerank_metrics import get_rerank_stats
from app.core.security import get_injection_stats
from app.core.shadow_traffic import get_shadow_stats
from app.core.workflow.best_of_n_metrics import get_best_of_n_stats
from app.core.workflow.metrics import get_tri_model_stats
from app.core.workflow.predictive_metrics import get_predictive_stats
from app.core.workflow.symbolic_metrics import get_symbolic_stats
from app.core.workflow.tournament_metrics import get_tournament_stats
from app.mcp.mcp_client_v2 import get_mcp_stats

router = APIRouter(tags=["metrics"])

#: Prometheus text exposition format (0.0.4).
PROMETHEUS_MEDIA_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _escape_label(value: str) -> str:
    """Escape a Prometheus label value (backslash, quote, newline)."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _render_prometheus(stats: dict[str, Any]) -> str:
    """Render cache counters in Prometheus text exposition format."""
    lines: list[str] = []
    for metric, field, help_text in (
        (
            "orya_tool_cache_hits_total",
            "hits",
            "Total tool-result cache hits per tool (M-21).",
        ),
        (
            "orya_tool_cache_misses_total",
            "misses",
            "Total tool-result cache misses per tool (M-21).",
        ),
    ):
        lines.append(f"# HELP {metric} {help_text}")
        lines.append(f"# TYPE {metric} counter")
        for tool in sorted(stats.get("tools", {})):
            value = stats["tools"][tool][field]
            lines.append(f'{metric}{{tool="{_escape_label(tool)}"}} {value}')
    return lines


def _render_injection_counters() -> list[str]:
    """Render the M-22 injection-detection counter (always one HELP/TYPE)."""
    metric = "orya_prompt_injection_warnings_total"
    lines = [
        f"# HELP {metric} Suspected prompt-injection detections (M-22).",
        f"# TYPE {metric} counter",
    ]
    stats = get_injection_stats()
    for source in sorted(stats["by_source"]):
        patterns = stats["by_source"][source]
        for pattern in sorted(patterns):
            labels = (
                f'source="{_escape_label(source)}",pattern="{_escape_label(pattern)}"'
            )
            lines.append(f"{metric}{{{labels}}} {patterns[pattern]}")
    return lines


def _render_switch_counters() -> list[str]:
    """Render the A-13 cost-aware model-switch counter (one HELP/TYPE)."""
    metric = "orya_cost_aware_switch_total"
    lines = [
        f"# HELP {metric} Cost-aware router model switches by label pair (A-13).",
        f"# TYPE {metric} counter",
    ]
    for (from_model, to_model), count in sorted(get_switch_stats().items()):
        labels = (
            f'from_model="{_escape_label(from_model)}",'
            f'to_model="{_escape_label(to_model)}"'
        )
        lines.append(f"{metric}{{{labels}}} {count}")
    return lines


def _render_cost_totals() -> list[str]:
    """Render the A-14 per-model spend counter (one HELP/TYPE)."""
    metric = "orya_llm_cost_usd_total"
    lines = [
        f"# HELP {metric} Total USD spend per model from llm.call spans (A-14).",
        f"# TYPE {metric} counter",
    ]
    for model, total in sorted(get_cost_totals().items()):
        lines.append(f'{metric}{{model="{_escape_label(model)}"}} {total}')
    return lines


def _render_langfuse_export_counters() -> list[str]:
    """Render the A-15 Langfuse OTLP export counters (one HELP/TYPE each)."""
    stats = get_export_stats()
    spans_metric = "orya_langfuse_export_spans_total"
    errors_metric = "orya_langfuse_export_errors_total"
    return [
        f"# HELP {spans_metric} Spans delivered to the Langfuse OTLP endpoint (A-15).",
        f"# TYPE {spans_metric} counter",
        f"{spans_metric} {stats['exported_total']}",
        f"# HELP {errors_metric} Spans dropped or failed by the Langfuse exporter (A-15).",
        f"# TYPE {errors_metric} counter",
        f"{errors_metric} {stats['failed_total']}",
    ]


def _render_pool_metrics() -> list[str]:
    """Render the A-20 connection-pool gauges/counters (HELP/TYPE always)."""
    size_metric = "orya_llm_pool_size"
    hit_metric = "orya_llm_pool_hit_rate"
    unhealthy_metric = "orya_llm_pool_unhealthy_total"
    lines = [
        f"# HELP {size_metric} Hot keepalive connections currently pooled per provider (A-20).",
        f"# TYPE {size_metric} gauge",
        f"# HELP {hit_metric} Cumulative pool acquire hit ratio per provider (A-20).",
        f"# TYPE {hit_metric} gauge",
        f"# HELP {unhealthy_metric} Connections killed by the health-check per provider (A-20).",
        f"# TYPE {unhealthy_metric} counter",
    ]
    for provider, stats in get_pool_stats().items():
        label = f'provider="{_escape_label(provider)}"'
        lines.append(f"{size_metric}{{{label}}} {stats['size']}")
        lines.append(f"{hit_metric}{{{label}}} {stats['hit_rate']:.4f}")
        lines.append(f"{unhealthy_metric}{{{label}}} {stats['unhealthy_total']}")
    return lines


def _render_experiment_metrics() -> list[str]:
    """Render P-07 sticky A/B counters (HELP/TYPE always present)."""
    stats = get_experiment_stats()
    assignment_metric = "orya_experiment_assignment_total"
    outcome_metric = "orya_experiment_outcome_total"
    cost_metric = "orya_experiment_cost_usd"
    feedback_metric = "orya_experiment_feedback_total"
    lines = [
        f"# HELP {assignment_metric} Sticky A/B variant assignments (P-07).",
        f"# TYPE {assignment_metric} counter",
        f"# HELP {outcome_metric} Scored A/B turns by outcome (P-07).",
        f"# TYPE {outcome_metric} counter",
        f"# HELP {cost_metric} USD spend attributed to A/B variants (P-07).",
        f"# TYPE {cost_metric} counter",
        f"# HELP {feedback_metric} Thumbs feedback by A/B variant (P-07).",
        f"# TYPE {feedback_metric} counter",
    ]
    for (experiment_id, variant), count in sorted(
        stats["assignments"].items(), key=lambda item: (item[0][0], item[0][1])
    ):
        labels = (
            f'experiment_id="{_escape_label(experiment_id)}",'
            f'variant="{_escape_label(variant)}"'
        )
        lines.append(f"{assignment_metric}{{{labels}}} {count}")
    for (experiment_id, variant, status), count in sorted(
        stats["outcomes"].items(), key=lambda item: tuple(map(str, item[0]))
    ):
        labels = (
            f'experiment_id="{_escape_label(experiment_id)}",'
            f'variant="{_escape_label(variant)}",status="{_escape_label(status)}"'
        )
        lines.append(f"{outcome_metric}{{{labels}}} {count}")
    for (experiment_id, variant), total in sorted(
        stats["cost_usd"].items(), key=lambda item: (item[0][0], item[0][1])
    ):
        labels = (
            f'experiment_id="{_escape_label(experiment_id)}",'
            f'variant="{_escape_label(variant)}"'
        )
        lines.append(f"{cost_metric}{{{labels}}} {total:.6f}")
    for (experiment_id, variant, rating), count in sorted(
        stats["feedback"].items(), key=lambda item: tuple(map(str, item[0]))
    ):
        labels = (
            f'experiment_id="{_escape_label(experiment_id)}",'
            f'variant="{_escape_label(variant)}",rating="{_escape_label(rating)}"'
        )
        lines.append(f"{feedback_metric}{{{labels}}} {count}")
    return lines


def _render_epoch_metrics() -> list[str]:
    """Render P-09 epoch/prompt-cache counters (HELP/TYPE always present)."""
    stats = get_epoch_stats()
    bumps = "orya_context_epoch_total"
    hits = "orya_prompt_cache_hits_total"
    misses = "orya_prompt_cache_misses_total"
    rate = "orya_prompt_cache_hit_rate"
    lines = [
        f"# HELP {bumps} Context-epoch bumps by reason (P-09).",
        f"# TYPE {bumps} counter",
        f"# HELP {hits} Stable-prefix cache hits (P-09).",
        f"# TYPE {hits} counter",
        f"{hits} {stats['cache_hits']}",
        f"# HELP {misses} Stable-prefix cache misses (P-09).",
        f"# TYPE {misses} counter",
        f"{misses} {stats['cache_misses']}",
        f"# HELP {rate} Stable-prefix cache hit ratio (P-09).",
        f"# TYPE {rate} gauge",
    ]
    for reason in sorted(stats["epochs_total"]):
        labels = f'reason="{_escape_label(reason)}"'
        lines.append(f"{bumps}{{{labels}}} {stats['epochs_total'][reason]}")
    total = stats["cache_hits"] + stats["cache_misses"]
    lines.append(
        f"{rate} {stats['cache_hits'] / total:.4f}" if total else f"{rate} 0.0"
    )
    return lines


def _render_llm_migration_metrics() -> list[str]:
    """Render P-10 canary counters (HELP/TYPE always present)."""
    stats = get_migration_stats()
    assignment_metric = "orya_llm_migration_assignment_total"
    outcome_metric = "orya_llm_migration_outcome_total"
    rollback_metric = "orya_llm_migration_rollback_total"
    phase_metric = "orya_llm_migration_phase"
    lines = [
        f"# HELP {assignment_metric} Sticky LLM canary assignments (P-10).",
        f"# TYPE {assignment_metric} counter",
        f"# HELP {outcome_metric} Scored LLM canary turns by outcome (P-10).",
        f"# TYPE {outcome_metric} counter",
        f"# HELP {rollback_metric} LLM migration rollbacks by reason (P-10).",
        f"# TYPE {rollback_metric} counter",
        f"# HELP {phase_metric} Active canary ramp percentage (P-10).",
        f"# TYPE {phase_metric} gauge",
    ]
    for (migration_id, phase, arm), count in sorted(
        stats["assignments"].items(), key=lambda item: tuple(map(str, item[0]))
    ):
        labels = (
            f'migration_id="{_escape_label(migration_id)}",'
            f'phase="{phase}",arm="{_escape_label(arm)}"'
        )
        lines.append(f"{assignment_metric}{{{labels}}} {count}")
    for (migration_id, arm, status), count in sorted(
        stats["outcomes"].items(), key=lambda item: tuple(map(str, item[0]))
    ):
        labels = (
            f'migration_id="{_escape_label(migration_id)}",'
            f'arm="{_escape_label(arm)}",status="{_escape_label(status)}"'
        )
        lines.append(f"{outcome_metric}{{{labels}}} {count}")
    for (migration_id, reason), count in sorted(
        stats["rollbacks"].items(), key=lambda item: tuple(map(str, item[0]))
    ):
        labels = (
            f'migration_id="{_escape_label(migration_id)}",'
            f'reason="{_escape_label(reason)}"'
        )
        lines.append(f"{rollback_metric}{{{labels}}} {count}")
    for migration_id, phase in sorted(stats["phase"].items()):
        labels = f'migration_id="{_escape_label(migration_id)}"'
        lines.append(f"{phase_metric}{{{labels}}} {phase}")
    return lines


def _render_shadow_metrics() -> list[str]:
    """Render P-11 dual-run counters (HELP/TYPE always present)."""
    stats = get_shadow_stats()
    runs = "orya_shadow_runs_total"
    degraded = "orya_shadow_degraded_total"
    duration = "orya_shadow_duration_ms"
    cost = "orya_shadow_cost_usd"
    failures = "orya_shadow_event_log_failures_total"
    lines = [
        f"# HELP {runs} Shadow runs by variant and outcome (P-11).",
        f"# TYPE {runs} counter",
        f"# HELP {degraded} Silent shadow degradations by reason (P-11).",
        f"# TYPE {degraded} counter",
        f"# HELP {duration} Average shadow run duration in milliseconds (P-11).",
        f"# TYPE {duration} gauge",
        f"{duration} {stats['duration_avg_ms']:.3f}",
        f"# HELP {cost} Estimated USD spend of shadow runs (P-11).",
        f"# TYPE {cost} counter",
        f"# HELP {failures} Shadow event-log append failures (P-11).",
        f"# TYPE {failures} counter",
        f"{failures} {stats['event_log_failures']}",
    ]
    for (variant, status), count in sorted(stats["runs"].items()):
        labels = f'variant="{_escape_label(variant)}",status="{_escape_label(status)}"'
        lines.append(f"{runs}{{{labels}}} {count}")
    for reason, count in sorted(stats["degraded"].items()):
        labels = f'reason="{_escape_label(reason)}"'
        lines.append(f"{degraded}{{{labels}}} {count}")
    for variant, usd in sorted(stats["cost_usd"].items()):
        labels = f'variant="{_escape_label(variant)}"'
        lines.append(f"{cost}{{{labels}}} {usd:.6f}")
    return lines


def _render_prefetch_metrics() -> list[str]:
    """Render P-16 read-ahead counters (HELP/TYPE always present)."""
    stats = get_prefetch_stats()
    hit = "orya_prefetch_hit_total"
    miss = "orya_prefetch_miss_total"
    skip = "orya_prefetch_skip_total"
    lines = [
        f"# HELP {hit} Read tool calls served from a prefetched cache entry (P-16).",
        f"# TYPE {hit} counter",
        f"{hit} {stats['hits']}",
        f"# HELP {miss} Prefetches not reused by a cached read call (P-16).",
        f"# TYPE {miss} counter",
        f"{miss} {stats['misses']}",
        f"# HELP {skip} Silent prefetch skips by reason (P-16).",
        f"# TYPE {skip} counter",
    ]
    for reason, count in sorted(stats["skips"].items()):
        labels = f'reason="{_escape_label(reason)}"'
        lines.append(f"{skip}{{{labels}}} {count}")
    return lines


def _render_rerank_metrics() -> list[str]:
    """Render P-25 rerank skip/fallback counters and cache hit rate."""
    stats = get_rerank_stats()
    skip = "orya_rerank_skip_total"
    fallback = "orya_rerank_fallback_total"
    rate = "orya_rerank_cache_hit_rate"
    lines = [
        f"# HELP {skip} Silent rerank skips by reason (P-25).",
        f"# TYPE {skip} counter",
        f"# HELP {fallback} Retrieval fallback steps by level (P-25).",
        f"# TYPE {fallback} counter",
        f"# HELP {rate} Rerank decision cache hit ratio (P-25).",
        f"# TYPE {rate} gauge",
        f"{rate} {stats['cache_hit_rate']:.4f}",
    ]
    for reason, count in sorted(stats["skips"].items()):
        labels = f'reason="{_escape_label(reason)}"'
        lines.append(f"{skip}{{{labels}}} {count}")
    for level, count in sorted(stats["fallbacks"].items()):
        labels = f'level="{_escape_label(level)}"'
        lines.append(f"{fallback}{{{labels}}} {count}")
    return lines


def _render_chaos_metrics() -> list[str]:
    """Render P-12 fault-injection counts (HELP/TYPE always present)."""
    metric = "orya_chaos_injection_total"
    lines = [
        f"# HELP {metric} Deliberate chaos fault injections by target (P-12).",
        f"# TYPE {metric} counter",
    ]
    for fault, count in sorted(get_chaos_stats().items()):
        lines.append(f'{metric}{{fault="{_escape_label(fault)}"}} {count}')
    return lines


def _render_backup_metrics() -> list[str]:
    """Render P-13 backup counters/gauges (HELP/TYPE always present)."""
    stats = get_backup_stats()
    lines: list[str] = []
    for key, help_text in (
        ("create", "Backup archives created (P-13)."),
        ("verify", "Backup verifications run (P-13)."),
        ("restore", "Backup restores (staging or applied, P-13)."),
        ("prune", "Backup retention passes (P-13)."),
        ("archive", "S3 archive uploads (P-13)."),
        ("failure", "Failed backup operations (P-13)."),
    ):
        metric = f"orya_backup_{key}_total"
        lines.extend(
            [
                f"# HELP {metric} {help_text}",
                f"# TYPE {metric} counter",
                f"{metric} {stats[key]}",
            ]
        )
    bytes_metric = "orya_backup_bytes_written"
    last_metric = "orya_backup_last_success_timestamp_seconds"
    lines.extend(
        [
            f"# HELP {bytes_metric} Bytes written by successful backups (P-13).",
            f"# TYPE {bytes_metric} counter",
            f"{bytes_metric} {stats['bytes_written']}",
            f"# HELP {last_metric} Unix timestamp of the last successful backup operation (P-13).",
            f"# TYPE {last_metric} gauge",
            f"{last_metric} {float(stats['last_success_ts']):.3f}",
        ]
    )
    return lines


def _render_span_metrics() -> list[str]:
    """Render the P-15 span throughput/latency metrics (HELP/TYPE always)."""
    stats = get_span_metrics()
    total_metric = "orya_agent_spans_total"
    avg_metric = "orya_agent_span_duration_ms_avg"
    max_metric = "orya_agent_span_duration_ms_max"
    lines = [
        f"# HELP {total_metric} Finished spans by type and status (P-15).",
        f"# TYPE {total_metric} counter",
        f"# HELP {avg_metric} Average finished-span duration in ms by type (P-15).",
        f"# TYPE {avg_metric} gauge",
        f"# HELP {max_metric} Maximum finished-span duration in ms by type (P-15).",
        f"# TYPE {max_metric} gauge",
    ]
    for (span_type, status), count in sorted(stats["spans_total"].items()):
        labels = (
            f'span_type="{_escape_label(span_type)}",status="{_escape_label(status)}"'
        )
        lines.append(f"{total_metric}{{{labels}}} {count}")
    for span_type, value in sorted(stats["duration_avg_ms"].items()):
        labels = f'span_type="{_escape_label(span_type)}"'
        lines.append(f"{avg_metric}{{{labels}}} {value:.3f}")
    for span_type, value in sorted(stats["duration_max_ms"].items()):
        labels = f'span_type="{_escape_label(span_type)}"'
        lines.append(f"{max_metric}{{{labels}}} {value:.3f}")
    return lines


def _render_batch_metrics() -> list[str]:
    """Render the P-20 benchmark counters (HELP/TYPE always present)."""
    stats = get_batch_stats()
    lines = [
        "# HELP orya_batch_run_total Batch tasks by final status (P-20).",
        "# TYPE orya_batch_run_total counter",
    ]
    for status in ("pass", "fail", "error", "timeout"):
        lines.append(
            f'orya_batch_run_total{{status="{status}"}} {stats["runs"].get(status, 0)}'
        )
    lines.extend(
        [
            "# HELP orya_batch_run_duration_ms Average batch task duration (P-20).",
            "# TYPE orya_batch_run_duration_ms gauge",
            f"orya_batch_run_duration_ms {stats['duration_ms_avg']:.3f}",
            "# HELP orya_batch_pass_rate Share of passing tasks (P-20).",
            "# TYPE orya_batch_pass_rate gauge",
            f"orya_batch_pass_rate {stats['pass_rate']:.4f}",
        ]
    )
    return lines


def _render_tri_model_metrics() -> list[str]:
    """Render the B-25 verdict/replan counters (HELP/TYPE always present)."""
    stats = get_tri_model_stats()
    lines = [
        "# HELP orya_tri_model_verdict Tri-model verdicts by outcome (B-25).",
        "# TYPE orya_tri_model_verdict counter",
    ]
    for verdict in ("pass", "fail", "replan"):
        lines.append(
            f'orya_tri_model_verdict{{verdict="{verdict}"}} '
            f"{stats['verdicts'].get(verdict, 0)}"
        )
    lines.extend(
        [
            "# HELP orya_tri_model_replan_total Bounded replan executions (B-25).",
            "# TYPE orya_tri_model_replan_total counter",
            f"orya_tri_model_replan_total {stats['replans']}",
            "# HELP orya_tri_model_early_abort_total Executors stopped by partial early-fail verdicts (P-24).",
            "# TYPE orya_tri_model_early_abort_total counter",
            f"orya_tri_model_early_abort_total {stats['early_aborts']}",
            "# HELP orya_tri_model_concurrent_total Testers started on a partial diff (P-24).",
            "# TYPE orya_tri_model_concurrent_total counter",
            f"orya_tri_model_concurrent_total {stats['concurrent_tests']}",
            "# HELP orya_tri_model_partial_restart_total Testers restarted after a malformed partial diff (P-24).",
            "# TYPE orya_tri_model_partial_restart_total counter",
            f"orya_tri_model_partial_restart_total {stats['partial_restarts']}",
        ]
    )
    return lines


def _render_tournament_metrics() -> list[str]:
    """Render the P-23 verdict/cost/win-rate series (HELP/TYPE always present)."""
    stats = get_tournament_stats()
    lines = [
        "# HELP orya_tournament_total Tournament outcomes by verdict (P-23).",
        "# TYPE orya_tournament_total counter",
    ]
    for verdict in ("pass", "fail", "replan", "all_failed", "degraded"):
        label = _escape_label(verdict)
        lines.append(
            f'orya_tournament_total{{verdict="{label}"}} '
            f"{stats['verdicts'].get(verdict, 0)}"
        )
    lines.extend(
        [
            "# HELP orya_tournament_cost_usd USD spent by tournaments and judges (P-23).",
            "# TYPE orya_tournament_cost_usd counter",
            f"orya_tournament_cost_usd {stats['cost_usd']}",
            "# HELP orya_tournament_win_rate Share of tournaments with a judge winner (P-23).",
            "# TYPE orya_tournament_win_rate gauge",
            f"orya_tournament_win_rate {stats['win_rate']}",
            "# HELP orya_tournament_replan_total Bounded replans after judge disagreement (P-23).",
            "# TYPE orya_tournament_replan_total counter",
            f"orya_tournament_replan_total {stats['replans']}",
            "# HELP orya_tournament_degraded_total Cost-driven single-executor degrades (P-23).",
            "# TYPE orya_tournament_degraded_total counter",
            f"orya_tournament_degraded_total {stats['degrades']}",
        ]
    )
    return lines


def _render_best_of_n_metrics() -> list[str]:
    """Render the P-26 verdict/tie-break series (HELP/TYPE always present)."""
    stats = get_best_of_n_stats()
    lines = [
        "# HELP orya_best_of_n_total Best-of-N outcomes by verdict (P-26).",
        "# TYPE orya_best_of_n_total counter",
    ]
    for verdict in ("pass", "fail", "all_failed", "degraded"):
        label = _escape_label(verdict)
        lines.append(
            f'orya_best_of_n_total{{verdict="{label}"}} '
            f"{stats['verdicts'].get(verdict, 0)}"
        )
    lines.extend(
        [
            "# HELP orya_best_of_n_tie_break_total Deterministic ties won by models[0] (P-26).",
            "# TYPE orya_best_of_n_tie_break_total counter",
            f"orya_best_of_n_tie_break_total {stats['tie_breaks']}",
            "# HELP orya_best_of_n_cost_usd USD spent by Best-of-N executors (P-26).",
            "# TYPE orya_best_of_n_cost_usd counter",
            f"orya_best_of_n_cost_usd {stats['cost_usd']}",
            "# HELP orya_best_of_n_win_rate Share of runs with a deterministic winner (P-26).",
            "# TYPE orya_best_of_n_win_rate gauge",
            f"orya_best_of_n_win_rate {stats['win_rate']}",
        ]
    )
    return lines


def _render_symbolic_metrics() -> list[str]:
    """Render the P-21 shortcut gauge/fallback counter (HELP/TYPE always present)."""
    stats = get_symbolic_stats()
    return [
        "# HELP orya_symbolic_shortcut_usage Share of turns with an executor bypass (P-21).",
        "# TYPE orya_symbolic_shortcut_usage gauge",
        f"orya_symbolic_shortcut_usage {float(stats['usage']):.4f}",
        "# HELP orya_symbolic_shortcut_fallback_total Symbolic intents that fell back to the executor (P-21).",
        "# TYPE orya_symbolic_shortcut_fallback_total counter",
        f"orya_symbolic_shortcut_fallback_total {stats['fallbacks']}",
    ]


def _render_predictive_metrics() -> list[str]:
    """Render the P-22 planner accuracy / miss counters (HELP/TYPE always)."""
    stats = get_predictive_stats()
    return [
        "# HELP orya_predictive_planner_accuracy Share of predictions that matched (P-22).",
        "# TYPE orya_predictive_planner_accuracy gauge",
        f"orya_predictive_planner_accuracy {float(stats['accuracy']):.4f}",
        "# HELP orya_predictive_planner_miss_total Prediction misses and failed ticks (P-22).",
        "# TYPE orya_predictive_planner_miss_total counter",
        f"orya_predictive_planner_miss_total {stats['miss_total']}",
    ]


def _render_heat_metrics() -> list[str]:
    """Render the DFC Heat Cache hit rate; DFC may not be initialized."""
    rate = 0.0
    try:
        from app.core.dfc.dfc import get_dfc

        rate = float(get_dfc().heat.get_stats().get("hit_rate", 0.0))
    except Exception:
        pass
    return [
        "# HELP orya_dfc_heat_hit_rate Share of Heat Cache lookups that hit (P-22).",
        "# TYPE orya_dfc_heat_hit_rate gauge",
        f"orya_dfc_heat_hit_rate {rate:.4f}",
    ]


def _render_learn_metrics() -> list[str]:
    """Render the P-19 learn-reuse gauges (HELP/TYPE always present)."""
    report = get_learn_eval_report()
    rate_metric = "orya_learn_reuse_rate"
    total_metric = "orya_learn_patterns_total"
    reused_metric = "orya_learn_reused_total"
    l0_metric = "orya_memory_l0_bytes"
    l1_metric = "orya_memory_l1_bytes"
    return [
        f"# HELP {l0_metric} L0 markdown memory footprint in bytes (P-19).",
        f"# TYPE {l0_metric} gauge",
        f"{l0_metric} {report.l0_bytes}",
        f"# HELP {l1_metric} L1 SQLite FTS5 footprint in bytes (P-19).",
        f"# TYPE {l1_metric} gauge",
        f"{l1_metric} {report.l1_bytes}",
        f"# HELP {rate_metric} Share of learned patterns reused in the look-back window (P-19).",
        f"# TYPE {rate_metric} gauge",
        f"{rate_metric} {report.reuse_rate:.4f}",
        f"# HELP {total_metric} Learned patterns considered by the nightly eval (P-19).",
        f"# TYPE {total_metric} gauge",
        f"{total_metric} {report.patterns_total}",
        f"# HELP {reused_metric} Learned patterns reused at least once (P-19).",
        f"# TYPE {reused_metric} gauge",
        f"{reused_metric} {report.patterns_reused}",
    ]


def _render_mcp_metrics() -> list[str]:
    """Render P-28/P-29 MCP series (HELP/TYPE always present)."""
    stats = get_mcp_stats()
    lines = [
        "# HELP orya_mcp_call_total External MCP tool calls by server and status (P-28).",
        "# TYPE orya_mcp_call_total counter",
        "# HELP orya_mcp_tool_count MCP tools discovered per server (P-28).",
        "# TYPE orya_mcp_tool_count gauge",
        "# HELP orya_mcp_server_up MCP server session health: 1 up, 0 down/degraded (P-28).",
        "# TYPE orya_mcp_server_up gauge",
        "# HELP orya_mcp_circuit_open MCP circuit breaker state: 1 open/half-open (P-29).",
        "# TYPE orya_mcp_circuit_open gauge",
        "# HELP orya_mcp_tool_refresh_total MCP tool cache refreshes per server (P-29).",
        "# TYPE orya_mcp_tool_refresh_total counter",
        "# HELP orya_mcp_payload_truncated_total MCP results capped at the size limit (P-29).",
        "# TYPE orya_mcp_payload_truncated_total counter",
    ]
    for name, stat in sorted(stats.items()):
        server = _escape_label(name)
        up = 1 if stat["up"] and not stat["degraded"] else 0
        lines.append(f'orya_mcp_server_up{{server="{server}"}} {up}')
        lines.append(f'orya_mcp_tool_count{{server="{server}"}} {stat["tools"]}')
        open_state = 1 if stat.get("circuit_state", "closed") != "closed" else 0
        lines.append(f'orya_mcp_circuit_open{{server="{server}"}} {open_state}')
        lines.append(
            f'orya_mcp_tool_refresh_total{{server="{server}"}} '
            f"{stat.get('tool_changes', 0)}"
        )
        lines.append(
            f'orya_mcp_payload_truncated_total{{server="{server}"}} '
            f"{stat.get('payload_truncated', 0)}"
        )
        for status, count in sorted(stat["calls"].items()):
            label = _escape_label(status)
            lines.append(
                f'orya_mcp_call_total{{server="{server}",status="{label}"}} {count}'
            )
    return lines


def _render_lsp_metrics() -> list[str]:
    """Render P-32 LSP tool/lifecycle series (HELP/TYPE always present)."""
    stats = get_lsp_stats()
    lines = [
        "# HELP orya_lsp_tool_total LSP tool calls by tool, language and status (P-32).",
        "# TYPE orya_lsp_tool_total counter",
        "# HELP orya_lsp_server_uptime_seconds Uptime of running LSP servers (P-32).",
        "# TYPE orya_lsp_server_uptime_seconds gauge",
        "# HELP orya_lsp_language_disabled Language without a usable LSP binary (P-32).",
        "# TYPE orya_lsp_language_disabled gauge",
    ]
    for (tool, language, status), count in sorted(stats["calls"].items()):
        lines.append(
            f'orya_lsp_tool_total{{tool="{_escape_label(tool)}",'
            f'language="{_escape_label(language)}",'
            f'status="{_escape_label(status)}"}} {count}'
        )
    for language, seconds in sorted(stats["uptime_seconds"].items()):
        lines.append(
            f'orya_lsp_server_uptime_seconds{{language="{_escape_label(language)}"}} '
            f"{seconds:.3f}"
        )
    for language, disabled in sorted(stats["disabled"].items()):
        lines.append(
            f'orya_lsp_language_disabled{{language="{_escape_label(language)}"}} '
            f"{int(bool(disabled))}"
        )
    return lines


def _render_acp_metrics() -> list[str]:
    """Render the P-30 ACP session/chunk/permission counters."""
    stats = get_acp_stats()
    lines = [
        "# HELP orya_acp_session_total ACP sessions created (P-30).",
        "# TYPE orya_acp_session_total counter",
        f"orya_acp_session_total {stats['sessions']}",
        "# HELP orya_acp_message_chunks_total Streamed ACP agent message chunks (P-30).",
        "# TYPE orya_acp_message_chunks_total counter",
        f"orya_acp_message_chunks_total {stats['message_chunks']}",
        "# HELP orya_acp_permission_total ACP permission decisions by decision (P-30).",
        "# TYPE orya_acp_permission_total counter",
    ]
    for decision in sorted(stats["permissions"]):
        label = _escape_label(decision)
        lines.append(
            f'orya_acp_permission_total{{decision="{label}"}} '
            f"{stats['permissions'][decision]}"
        )
    return lines


def _render_agent_mode_metrics() -> list[str]:
    """Render P-41 per-mode turn counter (HELP/TYPE always present)."""
    metric = "orya_agent_mode_turns_total"
    lines = [
        f"# HELP {metric} Turns executed by persistent agent mode (P-41).",
        f"# TYPE {metric} counter",
    ]
    stats = get_agent_mode_turn_stats()
    for mode in sorted(set(AGENT_MODES) | set(stats)):
        lines.append(f'{metric}{{mode="{_escape_label(mode)}"}} {stats.get(mode, 0)}')
    return lines


@router.get("/metrics")
async def metrics() -> Response:
    """Prometheus exposition: cache (M-21), injection (M-22), switch (A-13), cost (A-14), Langfuse export (A-15), pool (A-20), experiments (P-07), epoch (P-09), LLM migration (P-10), shadow (P-11), chaos (P-12), backup (P-13), spans (P-15), prefetch (P-16), tri-model (B-25), learn-reuse (P-19), batch (P-20), symbolic shortcut (P-21), predictive planner (P-22), tournament (P-23), rerank policy (P-25), best-of-N (P-26), external MCP servers (P-28), MCP hardening (P-29), ACP server (P-30), LSP expansion (P-32), agent modes (P-41)."""
    lines = (
        _render_prometheus(get_cache_stats())
        + _render_chaos_metrics()
        + _render_backup_metrics()
        + _render_injection_counters()
        + _render_switch_counters()
        + _render_cost_totals()
        + _render_langfuse_export_counters()
        + _render_pool_metrics()
        + _render_experiment_metrics()
        + _render_epoch_metrics()
        + _render_llm_migration_metrics()
        + _render_shadow_metrics()
        + _render_span_metrics()
        + _render_prefetch_metrics()
        + _render_rerank_metrics()
        + _render_tri_model_metrics()
        + _render_tournament_metrics()
        + _render_best_of_n_metrics()
        + _render_symbolic_metrics()
        + _render_predictive_metrics()
        + _render_heat_metrics()
        + _render_learn_metrics()
        + _render_batch_metrics()
        + _render_mcp_metrics()
        + _render_acp_metrics()
        + _render_lsp_metrics()
        + _render_agent_mode_metrics()
    )
    return Response(content="\n".join(lines) + "\n", media_type=PROMETHEUS_MEDIA_TYPE)


@router.get("/tools/cache-stats")
async def cache_stats() -> dict[str, Any]:
    """Per-tool cache statistics: hits, misses, hit_rate, backend, TTL."""
    return get_cache_stats()
