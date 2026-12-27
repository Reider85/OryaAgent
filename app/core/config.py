"""Application settings (M-02) — the single source of typed configuration.

All runtime parameters live here: LLM seam, database, Redis, L0 memory,
permission policy, logging, plus placeholders for future phases (ALPHA:
auth/observability; BETA: UI ports; PROD: OriaHS).

Config sources by priority (highest first):
1. Environment variables (and ``.env`` in the working directory).
2. ``~/.orya/config.yaml`` — multi-provider config with ``${ENV_VAR}``
   substitution (API keys are never stored as plaintext).
3. Field defaults in :class:`Settings`.

The ``~/.orya/config.yaml`` fallback is only applied to fields that were
*not* set explicitly via env vars or ``.env`` — this keeps the M-01 LLM
seam resolution chain (arg -> env -> user config -> registry default)
intact while exposing a single ``get_settings()`` entry point.

Usage::

    from app.core.config import get_settings
    settings = get_settings()
    settings.llm_provider  # "anthropic" (or env/config override)
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

_DEFAULT_DATABASE_URL = "postgresql://orya:orya_password@localhost:5432/orya_sessions"
_DEFAULT_REDIS_URL = "redis://localhost:6379"

_ALLOWED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_LOCALHOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# field -> ((accepted env names), (yaml path inside ~/.orya/config.yaml))
# A yaml fallback is applied only when none of the env names are set AND the
# value did not come from a .env file.
_YAML_FALLBACKS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "llm_provider": (("ORYA_LLM_PROVIDER",), ("llm", "default_provider")),
    "llm_model": (("ORYA_LLM_MODEL",), ("llm", "default_model")),
    "database_url": (
        ("DATABASE_URL", "ORYA_DATABASE_URL"),
        ("database_url",),
    ),
    "redis_url": (("REDIS_URL", "ORYA_REDIS_URL"), ("redis_url",)),
    "memory_dir": (("ORYA_MEMORY_DIR",), ("memory_dir",)),
    "memory_compact_interval_s": (
        ("ORYA_MEMORY_COMPACT_INTERVAL_SECONDS",),
        ("memory_compact_interval_s",),
    ),
    "memory_search_enabled": (
        ("ORYA_MEMORY_SEARCH_ENABLED",),
        ("memory_search", "enabled"),
    ),
    "memory_search_collection": (
        ("ORYA_MEMORY_SEARCH_COLLECTION",),
        ("memory_search", "collection"),
    ),
    "memory_search_project": (
        ("ORYA_MEMORY_SEARCH_PROJECT",),
        ("memory_search", "project"),
    ),
    "memory_search_lexical_weight": (
        ("ORYA_MEMORY_SEARCH_LEXICAL_WEIGHT",),
        ("memory_search", "lexical_weight"),
    ),
    "memory_search_semantic_weight": (
        ("ORYA_MEMORY_SEARCH_SEMANTIC_WEIGHT",),
        ("memory_search", "semantic_weight"),
    ),
    "memory_l2_index_enabled": (
        ("ORYA_MEMORY_L2_INDEX_ENABLED",),
        ("memory_search", "l2_index_enabled"),
    ),
    "memory_embedding_url": (
        ("ORYA_MEMORY_EMBEDDING_URL",),
        ("memory_search", "embedding_url"),
    ),
    "rerank_policy_enabled": (
        ("ORYA_RERANK_POLICY_ENABLED",),
        ("rerank_policy", "enabled"),
    ),
    "rerank_short_query_max_words": (
        ("ORYA_RERANK_SHORT_QUERY_MAX_WORDS",),
        ("rerank_policy", "short_query_max_words"),
    ),
    "rerank_top_k_pre": (
        ("ORYA_RERANK_TOP_K_PRE",),
        ("rerank_policy", "top_k_pre"),
    ),
    "rerank_top_k_post": (
        ("ORYA_RERANK_TOP_K_POST",),
        ("rerank_policy", "top_k_post"),
    ),
    "rerank_cache_max_entries": (
        ("ORYA_RERANK_CACHE_MAX_ENTRIES",),
        ("rerank_policy", "cache_max_entries"),
    ),
    "rerank_cache_ttl_seconds": (
        ("ORYA_RERANK_CACHE_TTL_SECONDS",),
        ("rerank_policy", "cache_ttl_seconds"),
    ),
    "agents_md_enabled": (
        ("ORYA_AGENTS_MD_ENABLED",),
        ("agents_md", "enabled"),
    ),
    "agents_md_global_dir": (
        ("ORYA_AGENTS_MD_GLOBAL_DIR",),
        ("agents_md", "global_dir"),
    ),
    "agents_md_filenames": (
        ("ORYA_AGENTS_MD_FILENAMES",),
        ("agents_md", "filenames"),
    ),
    "agents_md_instruction_globs": (
        ("ORYA_AGENTS_MD_INSTRUCTION_GLOBS",),
        ("agents_md", "instruction_globs"),
    ),
    "agents_md_max_file_bytes": (
        ("ORYA_AGENTS_MD_MAX_FILE_BYTES",),
        ("agents_md", "max_file_bytes"),
    ),
    "agents_md_max_total_bytes": (
        ("ORYA_AGENTS_MD_MAX_TOTAL_BYTES",),
        ("agents_md", "max_total_bytes"),
    ),
    "agents_md_reference_max_depth": (
        ("ORYA_AGENTS_MD_REFERENCE_MAX_DEPTH",),
        ("agents_md", "reference_max_depth"),
    ),
    "agents_md_shell_timeout_s": (
        ("ORYA_AGENTS_MD_SHELL_TIMEOUT_S",),
        ("agents_md", "shell_timeout_s"),
    ),
    "agents_md_shell_output_max_bytes": (
        ("ORYA_AGENTS_MD_SHELL_OUTPUT_MAX_BYTES",),
        ("agents_md", "shell_output_max_bytes"),
    ),
    "sessions_dir": (("ORYA_SESSIONS_DIR",), ("sessions_dir",)),
    "backup_dir": (("ORYA_BACKUP_DIR",), ("backup", "dir")),
    "backup_enabled": (("ORYA_BACKUP_ENABLED",), ("backup", "enabled")),
    "backup_retention_days": (
        ("ORYA_BACKUP_RETENTION_DAYS",),
        ("backup", "retention_days"),
    ),
    "backup_archive_retention_days": (
        ("ORYA_BACKUP_ARCHIVE_RETENTION_DAYS",),
        ("backup", "archive_retention_days"),
    ),
    "backup_s3_enabled": (("ORYA_BACKUP_S3_ENABLED",), ("backup", "s3_enabled")),
    "backup_s3_bucket": (("ORYA_BACKUP_S3_BUCKET",), ("backup", "s3_bucket")),
    "backup_s3_prefix": (("ORYA_BACKUP_S3_PREFIX",), ("backup", "s3_prefix")),
    "backup_memory_l1_db": (("ORYA_MEMORY_L1_DB",), ("backup", "memory_l1_db")),
    "permission_policy": (
        ("ORYA_PERMISSION_POLICY", "PERMISSION_POLICY"),
        ("permission_policy",),
    ),
    "permissions_path": (
        ("ORYA_PERMISSIONS_PATH", "PERMISSIONS_PATH"),
        ("permissions_path",),
    ),
    "sandbox_enabled": (("ORYA_SANDBOX_ENABLED",), ("sandbox", "enabled")),
    "sandbox_egress_domains": (
        ("ORYA_SANDBOX_EGRESS_DOMAINS",),
        ("sandbox", "egress_domains"),
    ),
    "sandbox_proxy_url": (("ORYA_SANDBOX_PROXY_URL",), ("sandbox", "proxy_url")),
    "sandbox_memory_mb": (("ORYA_SANDBOX_MEMORY_MB",), ("sandbox", "memory_mb")),
    "sandbox_cpu_seconds": (("ORYA_SANDBOX_CPU_SECONDS",), ("sandbox", "cpu_seconds")),
    "sandbox_max_processes": (
        ("ORYA_SANDBOX_MAX_PROCESSES",),
        ("sandbox", "max_processes"),
    ),
    "sandbox_tmp_dir": (("ORYA_SANDBOX_TMP_DIR",), ("sandbox", "tmp_dir")),
    "recursion_limit": (
        ("ORYA_RECURSION_LIMIT", "RECURSION_LIMIT"),
        ("recursion_limit",),
    ),
    "context_max_tokens": (
        ("ORYA_CONTEXT_MAX_TOKENS", "CONTEXT_MAX_TOKENS"),
        ("context_max_tokens",),
    ),
    "log_level": (("LOG_LEVEL", "ORYA_LOG_LEVEL"), ("log_level",)),
    "github_actions_enabled": (
        ("GITHUB_ACTIONS_ENABLED", "ORYA_GITHUB_ACTIONS_ENABLED"),
        ("github_actions", "enabled"),
    ),
    "local_runners_enabled": (
        ("LOCAL_RUNNERS_ENABLED", "ORYA_LOCAL_RUNNERS_ENABLED"),
        ("github_actions", "local_runners_enabled"),
    ),
    "github_actions_default_minutes": (
        ("GITHUB_ACTIONS_DEFAULT_MINUTES", "ORYA_GITHUB_ACTIONS_DEFAULT_MINUTES"),
        ("github_actions", "default_minutes"),
    ),
    "github_actions_switch_threshold": (
        ("GITHUB_ACTIONS_SWITCH_THRESHOLD", "ORYA_GITHUB_ACTIONS_SWITCH_THRESHOLD"),
        ("github_actions", "switch_threshold"),
    ),
    "github_actions_health_interval": (
        ("GITHUB_ACTIONS_HEALTH_INTERVAL", "ORYA_GITHUB_ACTIONS_HEALTH_INTERVAL"),
        ("github_actions", "health_interval"),
    ),
    "github_actions_workflows": (
        ("GITHUB_ACTIONS_WORKFLOWS", "ORYA_GITHUB_ACTIONS_WORKFLOWS"),
        ("github_actions", "workflows"),
    ),
    "concurrent_tester_enabled": (
        ("CONCURRENT_TESTER_ENABLED", "ORYA_CONCURRENT_TESTER_ENABLED"),
        ("workflow", "concurrent_tester_enabled"),
    ),
    "concurrent_tester_max_diff_chars": (
        (
            "CONCURRENT_TESTER_MAX_DIFF_CHARS",
            "ORYA_CONCURRENT_TESTER_MAX_DIFF_CHARS",
        ),
        ("workflow", "concurrent_tester_max_diff_chars"),
    ),
    "concurrent_tester_abort_ms": (
        ("CONCURRENT_TESTER_ABORT_MS", "ORYA_CONCURRENT_TESTER_ABORT_MS"),
        ("workflow", "concurrent_tester_abort_ms"),
    ),
    "concurrent_tester_min_confidence": (
        (
            "CONCURRENT_TESTER_MIN_CONFIDENCE",
            "ORYA_CONCURRENT_TESTER_MIN_CONFIDENCE",
        ),
        ("workflow", "concurrent_tester_min_confidence"),
    ),
}


class Settings(BaseSettings):
    """Typed application settings (pydantic-settings v2)."""

    # --- LLM seam (M-01/M-02) -------------------------------------------
    llm_provider: str = Field(
        default="anthropic",
        validation_alias=AliasChoices("ORYA_LLM_PROVIDER"),
        description="Default LLM provider key from providers.yaml",
    )
    llm_model: str = Field(
        default="claude-sonnet-3.5",
        validation_alias=AliasChoices("ORYA_LLM_MODEL"),
        description="Default model alias (models.yaml) or raw model_id",
    )
    llm_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_LLM_API_KEY"),
        description="Override API key; usually provider-specific env vars win",
    )
    llm_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_LLM_BASE_URL"),
        description="Endpoint override for OpenAI-compatible providers",
    )
    llm_temperature: float = Field(
        default=0.0,
        validation_alias=AliasChoices("ORYA_LLM_TEMPERATURE"),
    )
    llm_max_tokens: int = Field(
        default=8192,
        validation_alias=AliasChoices("ORYA_LLM_MAX_TOKENS"),
    )
    llm_timeout_s: float = Field(
        default=120.0,
        validation_alias=AliasChoices("ORYA_LLM_TIMEOUT_S"),
    )
    llm_trace_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_LLM_TRACE_ENABLED"),
        description=(
            "A-02: wrap get_llm() models in TracedChatModel so every seam "
            "invocation records an llm.call span; false returns the raw adapter"
        ),
    )
    llm_trace_exporter: Literal["off", "stdout"] = Field(
        default="off",
        validation_alias=AliasChoices("ORYA_LLM_TRACE_EXPORTER"),
        description=(
            "A-02: span transport — off keeps records in the in-process "
            "buffer only; stdout logs them as debug JSON"
        ),
    )
    permission_audit_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_PERMISSION_AUDIT_ENABLED"),
        description=(
            "A-03: emit agent.permission spans on permission decisions; "
            "false disables span construction (buffer still empty, no overhead)"
        ),
    )
    agent_obs_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("AGENT_OBS_ENABLED", "ORYA_AGENT_OBS_ENABLED"),
        description=(
            "A-16: OryaObservability integration kill-switch — gates "
            "agent.loop/tool.call/memory.write span emission and the SDK "
            "component probe; false = those spans are never constructed "
            "(llm.call/agent.permission keep their own switches)"
        ),
    )
    agent_obs_guardrail_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "AGENT_OBS_GUARDRAIL_ENABLED", "ORYA_AGENT_OBS_GUARDRAIL_ENABLED"
        ),
        description=(
            "A-16: PII masking of span content (task.input, tool io) via "
            "agent_obs PIIDetector; false = content passes unmasked "
            "(debugging only); detector unavailable = fail-closed redaction"
        ),
    )

    # --- Database (M-03) -------------------------------------------------
    database_url: str = Field(
        default=_DEFAULT_DATABASE_URL,
        validation_alias=AliasChoices("DATABASE_URL", "ORYA_DATABASE_URL"),
    )
    database_pool_size: int = Field(
        default=5,
        validation_alias=AliasChoices("DATABASE_POOL_SIZE", "ORYA_DATABASE_POOL_SIZE"),
    )
    database_max_overflow: int = Field(
        default=10,
        validation_alias=AliasChoices(
            "DATABASE_MAX_OVERFLOW", "ORYA_DATABASE_MAX_OVERFLOW"
        ),
    )

    # --- Redis (M-21) ----------------------------------------------------
    redis_url: str = Field(
        default=_DEFAULT_REDIS_URL,
        validation_alias=AliasChoices("REDIS_URL", "ORYA_REDIS_URL"),
    )
    cache_ttl_seconds: float = Field(
        default=300.0,
        validation_alias=AliasChoices("ORYA_CACHE_TTL_SECONDS", "CACHE_TTL_SECONDS"),
        description="Tool-result cache TTL (BACKLOG5 M-21: 5 minutes)",
    )
    cache_backend: Literal["auto", "memory", "redis"] = Field(
        default="auto",
        validation_alias=AliasChoices("ORYA_CACHE_BACKEND", "CACHE_BACKEND"),
        description=(
            "auto: probe Redis and fall back to memory; "
            "redis: require Redis at startup; memory: never use Redis"
        ),
    )
    cache_max_entries: int = Field(
        default=1024,
        ge=0,
        validation_alias=AliasChoices("ORYA_CACHE_MAX_ENTRIES", "CACHE_MAX_ENTRIES"),
        description="MemoryCache LRU capacity; 0 = unlimited (default: 1024)",
    )
    redis_pool_max_connections: int = Field(
        default=10,
        ge=1,
        validation_alias=AliasChoices(
            "ORYA_REDIS_POOL_MAX_CONNECTIONS", "REDIS_POOL_MAX_CONNECTIONS"
        ),
        description="Redis client pool max connections",
    )
    redis_socket_timeout_seconds: float = Field(
        default=5.0,
        ge=0.1,
        validation_alias=AliasChoices(
            "ORYA_REDIS_SOCKET_TIMEOUT_SECONDS", "REDIS_SOCKET_TIMEOUT_SECONDS"
        ),
        description="Redis client socket timeout in seconds",
    )

    # --- Speculative prefetch (P-16) --------------------------------------
    prefetch_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("ORYA_PREFETCH_ENABLED"),
        description=(
            "P-16: watch the model stream for partial read tool calls and "
            "warm the tool cache in detached tasks; default off"
        ),
    )
    prefetch_max_concurrent: int = Field(
        default=5,
        ge=1,
        validation_alias=AliasChoices("ORYA_PREFETCH_MAX_CONCURRENT"),
        description="P-16: max concurrent prefetch reads; extra calls are skipped",
    )

    # --- Streaming partial results (P-17) ---------------------------------
    streaming_partial_min_duration_seconds: float = Field(
        default=0.0,
        ge=0.0,
        validation_alias=AliasChoices(
            "ORYA_STREAMING_PARTIAL_MIN_DURATION_SECONDS",
            "STREAMING_PARTIAL_MIN_DURATION_SECONDS",
        ),
        description=(
            "P-17: suppress partial tool_progress frames for tools finishing "
            "faster than this many seconds (0 = rely on tool-side emission)"
        ),
    )

    # --- L0 memory (M-25, M-27) -------------------------------------------
    memory_dir: Path = Field(
        default=Path.home() / ".orya" / "memory",
        validation_alias=AliasChoices("ORYA_MEMORY_DIR"),
    )
    memory_compact_interval_s: int = Field(
        default=86400,
        validation_alias=AliasChoices("ORYA_MEMORY_COMPACT_INTERVAL_SECONDS"),
        description="L0 compaction period in seconds (M-27); 0 disables the worker",
    )

    # --- L2 memory / memory_search tool (P-18) -----------------------------
    memory_search_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_ENABLED"),
        description="P-18: memory_search kill-switch; disabled still emits a span",
    )
    memory_search_collection: str = Field(
        default="agent_memory",
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_COLLECTION"),
        description="P-18: OriaHS/Qdrant L2 collection name",
    )
    memory_search_project: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_PROJECT"),
        description="P-18: override for the current project (defaults to workspace name)",
    )
    memory_search_global_project: str = Field(
        default="__global__",
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_GLOBAL_PROJECT"),
        description="P-18: project tag shared by global memory items",
    )
    memory_search_top_k_max: int = Field(
        default=20,
        ge=1,
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_TOP_K_MAX"),
        description="P-18: upper bound for memory_search top_k",
    )
    memory_search_lexical_weight: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_LEXICAL_WEIGHT"),
        description="P-18: L1 FTS5 weight in the hybrid merge",
    )
    memory_search_semantic_weight: float = Field(
        default=0.6,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("ORYA_MEMORY_SEARCH_SEMANTIC_WEIGHT"),
        description="P-18: L2 semantic weight in the hybrid merge",
    )
    memory_l2_index_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("ORYA_MEMORY_L2_INDEX_ENABLED"),
        description="P-18: outbox → L2 indexing; off until an embedding backend is configured",
    )
    memory_l2_drain_interval_s: float = Field(
        default=1.0,
        ge=0.0,
        validation_alias=AliasChoices("ORYA_MEMORY_L2_DRAIN_INTERVAL_SECONDS"),
        description="P-18: drain-worker poll interval in seconds",
    )
    memory_embedding_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_MEMORY_EMBEDDING_URL"),
        description="P-18: optional HTTP embedding endpoint (bge-m3) for L2 indexing",
    )

    # --- Distributed tracing + offline-eval (P-19) -------------------------
    mcp_trace_propagation_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_MCP_TRACE_PROPAGATION_ENABLED"),
        description="P-19: inject W3C traceparent + MCP trace headers at the MCP boundary",
    )
    learn_eval_snapshot: Path = Field(
        default=Path.home() / ".orya" / "eval" / "agent_learn_quality.json",
        validation_alias=AliasChoices("ORYA_LEARN_EVAL_SNAPSHOT"),
        description="P-19: nightly learn-eval snapshot path read by /metrics",
    )
    learn_eval_window_days: int = Field(
        default=30,
        ge=1,
        validation_alias=AliasChoices("ORYA_LEARN_EVAL_WINDOW_DAYS"),
        description="P-19: look-back window for the learn_reuse_rate metric",
    )

    # --- Memory extractor (B-22) -------------------------------------------
    llm_memory_extractor_model: str = Field(
        default="claude-haiku",
        validation_alias=AliasChoices("ORYA_LLM_MEMORY_EXTRACTOR_MODEL"),
        description="Model for memory extraction (B-22); cheaper model for fact extraction",
    )
    memory_extractor_batch_size: int = Field(
        default=10,
        validation_alias=AliasChoices("ORYA_MEMORY_EXTRACTOR_BATCH_SIZE"),
        description="Number of messages before triggering batch extraction (B-22)",
    )
    memory_extractor_interval_min: int = Field(
        default=10,
        validation_alias=AliasChoices("ORYA_MEMORY_EXTRACTOR_INTERVAL_MINUTES"),
        description="Minimum interval between extractions in minutes (B-22)",
    )
    memory_extractor_confidence_threshold: float = Field(
        default=0.7,
        validation_alias=AliasChoices("ORYA_MEMORY_EXTRACTOR_CONFIDENCE_THRESHOLD"),
        description="Confidence threshold below which items are marked as needing review (B-22)",
    )

    # --- Session log (M-14) ----------------------------------------------
    sessions_dir: Path = Field(
        default=Path.home() / ".orya" / "sessions",
        validation_alias=AliasChoices("ORYA_SESSIONS_DIR"),
        description="JSONL projection directory ({session_id}.jsonl + .meta.json)",
    )

    # --- Backup & DR (P-13) -----------------------------------------------
    backup_dir: Path = Field(
        default=Path.home() / ".orya" / "backups",
        validation_alias=AliasChoices("ORYA_BACKUP_DIR"),
        description="Local backup archive directory (P-13)",
    )
    backup_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_BACKUP_ENABLED"),
        description="Kill-switch: disable all backup creation/archiving (P-13)",
    )
    backup_retention_days: int = Field(
        default=30,
        ge=1,
        validation_alias=AliasChoices("ORYA_BACKUP_RETENTION_DAYS"),
        description="Daily backup retention in days (P-13; ROADMAP4 §6.2.9)",
    )
    backup_archive_retention_days: int = Field(
        default=90,
        ge=1,
        validation_alias=AliasChoices("ORYA_BACKUP_ARCHIVE_RETENTION_DAYS"),
        description="S3 cold-archive retention in days (P-13; ROADMAP4 §6.2.9)",
    )
    backup_s3_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("ORYA_BACKUP_S3_ENABLED"),
        description=(
            "Kill-switch: upload archives/old sessions to S3 (P-13); off by "
            "default — needs AWS_* credentials or an S3-compatible endpoint"
        ),
    )
    backup_s3_bucket: str = Field(
        default="orya-backups",
        validation_alias=AliasChoices("ORYA_BACKUP_S3_BUCKET"),
        description="S3 bucket for P-13 base backups and session archives",
    )
    backup_s3_prefix: str = Field(
        default="orya",
        validation_alias=AliasChoices("ORYA_BACKUP_S3_PREFIX"),
        description="Key prefix inside the P-13 S3 bucket",
    )
    backup_memory_l1_db: Path = Field(
        default=Path("memory_l1.db"),
        validation_alias=AliasChoices("ORYA_MEMORY_L1_DB"),
        description=(
            "L1 SQLite FTS5 file (P-13); relative paths resolve against the "
            "process CWD — compose pins it into the persisted memory volume"
        ),
    )

    # --- UI (M-15/M-17, M-24) ---------------------------------------------
    api_url: str = Field(
        default="http://127.0.0.1:8000",
        validation_alias=AliasChoices("ORYA_API_URL"),
        description="FastAPI base URL the Chainlit UI calls over HTTP/SSE (M-24)",
    )
    ui_settings_path: Path = Field(
        default=Path.home() / ".orya" / "settings.json",
        validation_alias=AliasChoices("ORYA_UI_SETTINGS_PATH"),
        description="Settings-panel state: model, permission mode, allow-list (M-17)",
    )
    permission_prompt_timeout_s: int = Field(
        default=3600,
        ge=1,
        validation_alias=AliasChoices("ORYA_PERMISSION_PROMPT_TIMEOUT_S"),
        description=(
            "How long the Chainlit permission prompt waits for an answer "
            "before treating it as 'still paused' (never as an implicit deny)"
        ),
    )

    # --- Security (M-13, P-08) --------------------------------------------
    permission_policy: Literal["strict", "permissive", "auto"] = Field(
        default="strict",
        validation_alias=AliasChoices("ORYA_PERMISSION_POLICY", "PERMISSION_POLICY"),
    )
    permissions_path: Path = Field(
        default=Path.home() / ".orya" / "permissions.yml",
        validation_alias=AliasChoices("ORYA_PERMISSIONS_PATH", "PERMISSIONS_PATH"),
        description="User allow/deny rule overrides (ADR-004); absent -> defaults",
    )
    sandbox_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("ORYA_SANDBOX_ENABLED"),
        description="Enable sandbox for bash commands (P-08). Requires sandbox capability.",
    )
    sandbox_egress_domains: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("ORYA_SANDBOX_EGRESS_DOMAINS"),
        description="Allowed network domains for sandbox egress (empty = network denied).",
    )
    sandbox_proxy_url: str = Field(
        default="http://127.0.0.1:8899",
        validation_alias=AliasChoices("ORYA_SANDBOX_PROXY_URL"),
        description="HTTP(S) proxy URL for sandbox egress.",
    )
    sandbox_memory_mb: int = Field(
        default=2048,
        validation_alias=AliasChoices("ORYA_SANDBOX_MEMORY_MB"),
        description="Memory limit in MB for sandbox processes.",
    )
    sandbox_cpu_seconds: int = Field(
        default=300,
        validation_alias=AliasChoices("ORYA_SANDBOX_CPU_SECONDS"),
        description="CPU time limit in seconds for sandbox processes.",
    )
    sandbox_max_processes: int = Field(
        default=10,
        validation_alias=AliasChoices("ORYA_SANDBOX_MAX_PROCESSES"),
        description="Maximum concurrent processes in sandbox.",
    )
    sandbox_tmp_dir: Path = Field(
        default=Path.home() / ".orya" / "sandbox",
        validation_alias=AliasChoices("ORYA_SANDBOX_TMP_DIR"),
        description="Temporary directory for sandbox processes (P-08).",
    )

    # --- Agent loop (M-04) ------------------------------------------------
    recursion_limit: int = Field(
        default=100,
        validation_alias=AliasChoices("ORYA_RECURSION_LIMIT", "RECURSION_LIMIT"),
        description="Emergency LangGraph recursion_limit; the loop is stopped "
        "by conditions (no tool calls, doom loop, until) and soft-finalized "
        "before this hard backstop",
    )
    agent_soft_stop_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "ORYA_AGENT_SOFT_STOP_ENABLED", "AGENT_SOFT_STOP_ENABLED"
        ),
        description="Finalize with a text-only answer before recursion_limit "
        "instead of letting LangGraph raise GraphRecursionError",
    )
    agent_finalize_reserve: int = Field(
        default=4,
        validation_alias=AliasChoices(
            "ORYA_AGENT_FINALIZE_RESERVE", "AGENT_FINALIZE_RESERVE"
        ),
        description="Node-steps kept in reserve for the soft finalize call "
        "before recursion_limit",
    )
    doom_loop_threshold: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "ORYA_DOOM_LOOP_THRESHOLD", "DOOM_LOOP_THRESHOLD"
        ),
        description="Stop/ask when the same tool call with identical "
        "arguments repeats this many times (0 = disabled)",
    )
    doom_loop_action: Literal["ask", "finalize"] = Field(
        default="ask",
        validation_alias=AliasChoices("ORYA_DOOM_LOOP_ACTION", "DOOM_LOOP_ACTION"),
        description="Reaction to a detected doom loop: ask the user through "
        "the permission gate, or finalize immediately",
    )

    # --- Failure recovery (M-28) ------------------------------------------
    recovery_max_rounds: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "ORYA_RECOVERY_MAX_ROUNDS", "RECOVERY_MAX_ROUNDS"
        ),
        description="How many times a failed tool batch may trigger the "
        "recover node (alternatives requested from the LLM)",
    )
    recovery_variants: int = Field(
        default=5,
        validation_alias=AliasChoices("ORYA_RECOVERY_VARIANTS", "RECOVERY_VARIANTS"),
        description="How many alternative approaches the recover nudge asks "
        "the model to enumerate (one is attempted per round)",
    )
    llm_retry_attempts: int = Field(
        default=3,
        validation_alias=AliasChoices("ORYA_LLM_RETRY_ATTEMPTS", "LLM_RETRY_ATTEMPTS"),
        description="Total attempts of one LLM provider call incl. the "
        "first one (1 = no retry)",
    )
    llm_retry_backoff_seconds: float = Field(
        default=1.0,
        validation_alias=AliasChoices(
            "ORYA_LLM_RETRY_BACKOFF_SECONDS", "LLM_RETRY_BACKOFF_SECONDS"
        ),
        description="Base delay for the exponential LLM retry backoff "
        "(1s, 2s, 4s, ... capped at 30s)",
    )

    # --- Context manager (M-06) -------------------------------------------
    context_max_tokens: int = Field(
        default=120_000,
        validation_alias=AliasChoices("ORYA_CONTEXT_MAX_TOKENS", "CONTEXT_MAX_TOKENS"),
        description="Context-window budget; conversation history is trimmed to fit",
    )

    # --- Deployment profile (A-12) ----------------------------------------
    app_env: Literal["dev", "prod"] = Field(
        default="dev",
        validation_alias=AliasChoices("ORYA_ENV"),
        description=(
            "Deployment profile: dev keeps the MVP kill-switch defaults; "
            "prod refuses to boot unless auth, rate-limit and CORS are "
            "production-safe (A-12 fail-fast guard)"
        ),
    )

    # --- Logging ---------------------------------------------------------
    log_level: str = Field(
        default="INFO",
        validation_alias=AliasChoices("LOG_LEVEL", "ORYA_LOG_LEVEL"),
    )

    # --- Future phases (placeholders, unused in MVP) ---------------------
    # ALPHA: auth (A-00)
    auth_secret_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("AUTH_SECRET_KEY", "ORYA_AUTH_SECRET_KEY"),
    )
    auth_algorithm: str = Field(
        default="HS256",
        validation_alias=AliasChoices("AUTH_ALGORITHM", "ORYA_AUTH_ALGORITHM"),
    )
    auth_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("AUTH_ENABLED", "ORYA_AUTH_ENABLED"),
        description="Kill-switch: Bearer-JWT enforcement on all non-public "
        "endpoints (A-00); off by default so dev/tests keep working",
    )
    auth_token_ttl_s: int = Field(
        default=86_400,
        validation_alias=AliasChoices("AUTH_TOKEN_TTL_S", "ORYA_AUTH_TOKEN_TTL_S"),
        description="Lifetime of tokens minted by create_token()/`orya auth token`",
    )
    auth_public_paths: str = Field(
        default="/health,/docs,/redoc,/openapi.json,/metrics",
        validation_alias=AliasChoices("AUTH_PUBLIC_PATHS", "ORYA_AUTH_PUBLIC_PATHS"),
        description="CSV (or JSON array) of path prefixes exempt from JWT "
        "enforcement when auth is on",
    )
    # ALPHA: CORS (A-00)
    cors_origins: str = Field(
        default="*",
        validation_alias=AliasChoices("CORS_ORIGINS", "ORYA_CORS_ORIGINS"),
        description='Comma-separated allowed origins, or "*" for any',
    )
    # ALPHA: rate-limit (A-01)
    rate_limit_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("RATE_LIMIT_ENABLED", "ORYA_RATE_LIMIT_ENABLED"),
        description=(
            "Kill-switch: per-user (60 rpm) + per-endpoint (/learn 10 rpm) "
            "enforcement (A-01); off by default so dev/tests/UI keep working"
        ),
    )
    rate_limit_rpm: int = Field(
        default=60,
        validation_alias=AliasChoices("RATE_LIMIT_RPM", "ORYA_RATE_LIMIT_RPM"),
        description="Per-user requests-per-minute budget on every endpoint",
    )
    rate_limit_learn_rpm: int = Field(
        default=10,
        validation_alias=AliasChoices(
            "RATE_LIMIT_LEARN_RPM", "ORYA_RATE_LIMIT_LEARN_RPM"
        ),
        description="Tighter per-user RPM for the /learn endpoints (anti-abuse)",
    )
    rate_limit_backend: Literal["auto", "memory", "redis"] = Field(
        default="auto",
        validation_alias=AliasChoices("RATE_LIMIT_BACKEND", "ORYA_RATE_LIMIT_BACKEND"),
        description=(
            "auto: probe Redis and fall back to in-memory counters; "
            "redis: require Redis at startup; memory: never use Redis"
        ),
    )
    rate_limit_trusted_clients: str = Field(
        default="",
        validation_alias=AliasChoices(
            "RATE_LIMIT_TRUSTED_CLIENTS", "ORYA_TRUSTED_CLIENTS"
        ),
        description=(
            "CSV/JSON list of user ids or client IPs exempt from "
            "rate limiting (PROMPT_ALPHA §11 whitelist)"
        ),
    )
    # ALPHA: cost-aware model router (A-13)
    cost_router_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "COST_ROUTER_ENABLED", "ORYA_COST_ROUTER_ENABLED"
        ),
        description=(
            "Kill-switch: budget-based model degrade (A-13) — at >=70% of the "
            "daily budget the turn runs on the fallback model, at >=100% the "
            "request is refused with 429; off by default so dev/tests/UI keep "
            "working"
        ),
    )
    cost_router_fallback_model: str = Field(
        default="claude-haiku-3.5",
        validation_alias=AliasChoices(
            "COST_ROUTER_FALLBACK_MODEL", "ORYA_COST_ROUTER_FALLBACK_MODEL"
        ),
        description="models.yaml alias used when the budget degrade kicks in",
    )
    cost_budget_default_usd: float = Field(
        default=50.0,
        validation_alias=AliasChoices(
            "COST_BUDGET_DEFAULT_USD", "ORYA_COST_BUDGET_DEFAULT_USD"
        ),
        description=(
            "Daily per-identity budget in USD applied when no admin-set "
            "limit exists (Redis key orya:limit:{identity})"
        ),
    )
    cost_backend: Literal["auto", "memory", "redis"] = Field(
        default="auto",
        validation_alias=AliasChoices("COST_BACKEND", "ORYA_COST_BACKEND"),
        description=(
            "auto: probe Redis and fall back to in-memory spend counters; "
            "redis: require Redis at startup; memory: never use Redis"
        ),
    )
    # ALPHA: tiered model router (A-18)
    tiered_router_small_model: str = Field(
        default="claude-haiku-3.5",
        validation_alias=AliasChoices(
            "TIERED_ROUTER_SMALL_MODEL", "ORYA_TIERED_ROUTER_SMALL_MODEL"
        ),
        description=(
            "models.yaml alias for tier=small (A-18); an explicitly set env/"
            ".env value wins over the tiered_router.models.small list in the "
            "user config, which wins over this default"
        ),
    )
    tiered_router_large_model: str = Field(
        default="claude-sonnet-3.5",
        validation_alias=AliasChoices(
            "TIERED_ROUTER_LARGE_MODEL", "ORYA_TIERED_ROUTER_LARGE_MODEL"
        ),
        description=(
            "models.yaml alias for tier=large (A-18, the default tier); "
            "same precedence as tiered_router_small_model"
        ),
    )
    tiered_router_tournament_model: str = Field(
        default="claude-sonnet-3.5",
        validation_alias=AliasChoices(
            "TIERED_ROUTER_TOURNAMENT_MODEL", "ORYA_TIERED_ROUTER_TOURNAMENT_MODEL"
        ),
        description=(
            "models.yaml alias standing in for tier=tournament (A-18, the "
            "TournamentExecutor is PROD — ALPHA degrades tournament to large "
            "and ignores this value)"
        ),
    )
    # PROD: tournament executor + judge-mcp (P-23)
    tournament_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("TOURNAMENT_ENABLED", "ORYA_TOURNAMENT_ENABLED"),
        description=(
            "P-23 kill-switch: when the planner emits tier=tournament the "
            "tri-model graph runs TournamentExecutor instead of one executor; "
            "false keeps the previous degrade-to-large behaviour"
        ),
    )
    tournament_n: int = Field(
        default=3,
        validation_alias=AliasChoices("TOURNAMENT_N", "ORYA_TOURNAMENT_N"),
        ge=1,
        le=8,
        description="Number of parallel tournament executors (P-23, default 3)",
    )
    tournament_models: str = Field(
        default="claude-sonnet-3.5,deepseek-chat,claude-haiku-3.5",
        validation_alias=AliasChoices("TOURNAMENT_MODELS", "ORYA_TOURNAMENT_MODELS"),
        description=(
            "Comma-separated models.yaml aliases for the tournament executors "
            "(P-23); an explicit env/.env value wins over tournament.models in "
            "the user config"
        ),
    )
    tournament_temperatures: str = Field(
        default="0.3,0.7,1.0",
        validation_alias=AliasChoices(
            "TOURNAMENT_TEMPERATURES", "ORYA_TOURNAMENT_TEMPERATURES"
        ),
        description=(
            "Comma-separated sampling temperatures aligned with "
            "tournament_models (P-23); empty entries use the provider default"
        ),
    )
    tournament_max_cost_usd: float = Field(
        default=0.10,
        validation_alias=AliasChoices(
            "TOURNAMENT_MAX_COST_USD", "ORYA_TOURNAMENT_MAX_COST_USD"
        ),
        ge=0.0,
        description=(
            "Estimated per-turn tournament budget in USD (P-23): exceeding it "
            "degrades to a single executor before any model is started"
        ),
    )
    tournament_max_replans: int = Field(
        default=2,
        validation_alias=AliasChoices(
            "TOURNAMENT_MAX_REPLANS", "ORYA_TOURNAMENT_MAX_REPLANS"
        ),
        ge=0,
        le=2,
        description="Bounded replans on tournament disagreement (P-23, max 2)",
    )
    tournament_judge_model: str = Field(
        default="claude-sonnet-3.5",
        validation_alias=AliasChoices(
            "TOURNAMENT_JUDGE_MODEL", "ORYA_TOURNAMENT_JUDGE_MODEL"
        ),
        description=(
            "models.yaml alias used by the small judge model behind "
            "judge.select_winner (P-23)"
        ),
    )
    judge_mcp_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("JUDGE_MCP_ENABLED", "ORYA_JUDGE_MCP_ENABLED"),
        description=(
            "Call judge-mcp over its HTTP facade (P-23); false calls the same "
            "judge in-process so local runs and tests need no extra server"
        ),
    )
    judge_mcp_url: str = Field(
        default="http://localhost:8766",
        validation_alias=AliasChoices("JUDGE_MCP_URL", "ORYA_JUDGE_MCP_URL"),
        description="judge-mcp HTTP facade base URL (P-23)",
    )
    # PROD: Best-of-N — cheap simplified tournament (P-26)
    best_of_n_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("BEST_OF_N_ENABLED", "ORYA_BEST_OF_N_ENABLED"),
        description=(
            "P-26 kill-switch: with tier=tournament and a per-turn budget below "
            "best_of_n_budget_threshold_usd, run BestOfNExecutor instead of the "
            "full judge-backed tournament; false keeps P-23 behaviour"
        ),
    )
    best_of_n_budget_threshold_usd: float = Field(
        default=0.05,
        validation_alias=AliasChoices(
            "BEST_OF_N_BUDGET_THRESHOLD_USD", "ORYA_BEST_OF_N_BUDGET_THRESHOLD_USD"
        ),
        ge=0.0,
        description=(
            "Budget below which tier=tournament uses the cheaper 2-executor "
            "Best-of-N path instead of the full tournament (P-26)"
        ),
    )
    best_of_n_n: int = Field(
        default=2,
        validation_alias=AliasChoices("BEST_OF_N_N", "ORYA_BEST_OF_N_N"),
        ge=2,
        le=8,
        description="Number of parallel Best-of-N executors (P-26, default 2)",
    )
    best_of_n_model: str = Field(
        default="claude-sonnet-3.5",
        validation_alias=AliasChoices("BEST_OF_N_MODEL", "ORYA_BEST_OF_N_MODEL"),
        description=(
            "models.yaml alias shared by all Best-of-N executors (P-26); "
            "temperatures differentiate the candidates"
        ),
    )
    best_of_n_temperatures: str = Field(
        default="0.3,0.7",
        validation_alias=AliasChoices(
            "BEST_OF_N_TEMPERATURES", "ORYA_BEST_OF_N_TEMPERATURES"
        ),
        description=(
            "Comma-separated sampling temperatures aligned with the "
            "Best-of-N executors (P-26)"
        ),
    )
    # PROD: multi-tenant row-level security (P-06)
    rls_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("RLS_ENABLED", "ORYA_RLS_ENABLED"),
        description=(
            "Kill-switch for tenant isolation (P-06): validate X-Tenant-ID and "
            "scope rate-limits, budgets and model policies per tenant; off by "
            "default so v7 stays single-tenant"
        ),
    )
    tenant_policies_json: str = Field(
        default="",
        validation_alias=AliasChoices("TENANT_POLICIES", "ORYA_TENANT_POLICIES"),
        description=(
            "JSON object of per-tenant overrides (rate_limit_rpm, "
            "rate_limit_learn_rpm, daily_budget_usd, allowed_models); wins over "
            "the tenants: block in the user config"
        ),
    )
    # PROD: sticky A/B experiments (P-07)
    experiments_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "EXPERIMENTS_ENABLED", "ORYA_EXPERIMENTS_ENABLED"
        ),
        description=(
            "Kill-switch for the A/B framework (P-07): sticky per-user variant "
            "assignment, per-variant daily metrics and sequential testing; off "
            "by default so dev/tests/UI keep working unchanged"
        ),
    )
    experiments_config_json: str = Field(
        default="",
        validation_alias=AliasChoices("EXPERIMENTS_CONFIG", "ORYA_EXPERIMENTS_CONFIG"),
        description=(
            "JSON object of experiment definitions keyed by experiment_id "
            "(variants, sequential_config, sticky_salt); wins over the "
            "experiments: block in the user config"
        ),
    )
    # PROD: sticky LLM model migrations (P-10)
    llm_migration_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "LLM_MIGRATION_ENABLED", "ORYA_LLM_MIGRATION_ENABLED"
        ),
        description=(
            "Kill-switch for the LLM-migration framework (P-10): sticky canary "
            "ramp 1/5/25/50/100%, pre-switch session snapshots and rollback; "
            "off by default so dev/tests/UI keep the unchanged selection path"
        ),
    )
    llm_migration_config_json: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LLM_MIGRATION_CONFIG", "ORYA_LLM_MIGRATION_CONFIG"
        ),
        description=(
            "JSON object of LLM migrations keyed by migration_id (old_model, "
            "new_model, old_provider, new_provider, sticky_salt, config); wins "
            "over the llm_migration: block in the user config"
        ),
    )
    # PROD: shadow-traffic dual prompt-version runs (P-11)
    shadow_traffic_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SHADOW_TRAFFIC_ENABLED", "ORYA_SHADOW_TRAFFIC_ENABLED"
        ),
        description=(
            "Kill-switch for shadow-traffic (P-11): each turn also runs the "
            "non-assigned A/B prompt version in an isolated graph; the client "
            "only ever sees the primary reply. Off by default"
        ),
    )
    shadow_max_cost_usd: float = Field(
        default=0.10,
        gt=0,
        validation_alias=AliasChoices(
            "SHADOW_MAX_COST_USD", "ORYA_SHADOW_MAX_COST_USD"
        ),
        description=(
            "P-11: pre-flight upper bound in USD for one shadow run; over the "
            "cap the run degrades silently instead of being started"
        ),
    )
    # PROD: chaos engineering fault injection (P-12)
    chaos_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("CHAOS_ENABLED", "ORYA_CHAOS_ENABLED"),
        description=(
            "Kill-switch for chaos fault injection (P-12). Off by default so "
            "dev/tests/UI keep working; enable only for non-prod drills"
        ),
    )
    chaos_faults: str = Field(
        default="",
        validation_alias=AliasChoices("CHAOS_FAULTS", "ORYA_CHAOS_FAULTS"),
        description=(
            "P-12: comma-separated faults pre-activated at startup "
            "(oriahs_down, postgres_down, llm_delay, redis_full)"
        ),
    )
    chaos_llm_delay_seconds: float = Field(
        default=5.0,
        ge=0,
        validation_alias=AliasChoices(
            "CHAOS_LLM_DELAY_SECONDS", "ORYA_CHAOS_LLM_DELAY_SECONDS"
        ),
        description="P-12: injected LLM delay while the llm_delay fault is active",
    )
    # PROD: batch prompt pipeline / built-in benchmark (P-20)
    batch_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("BATCH_ENABLED", "ORYA_BATCH_ENABLED"),
        description=(
            "Kill-switch for the P-20 batch pipeline: enables the batch "
            "endpoints and the built-in prompts.yml benchmark. Off by default"
        ),
    )
    batch_parallel: int = Field(
        default=4,
        ge=1,
        le=32,
        validation_alias=AliasChoices("BATCH_PARALLEL", "ORYA_BATCH_PARALLEL"),
        description="P-20: default number of benchmark prompts executed in parallel",
    )
    batch_timeout_s: int = Field(
        default=3600,
        ge=1,
        validation_alias=AliasChoices("BATCH_TIMEOUT_S", "ORYA_BATCH_TIMEOUT_S"),
        description="P-20: maximum duration of one batch run in seconds",
    )
    batch_output_dir: str = Field(
        default="~/.orya/batch",
        validation_alias=AliasChoices("BATCH_OUTPUT_DIR", "ORYA_BATCH_OUTPUT_DIR"),
        description="P-20: directory used for results.jsonl and async job artifacts",
    )
    # ALPHA: session-log encryption at rest (A-05)
    session_log_encryption_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SESSION_LOG_ENCRYPTION_ENABLED",
            "ORYA_SESSION_LOG_ENCRYPTION_ENABLED",
        ),
        description=(
            "Kill-switch: encrypt session-log payload columns "
            "(messages.content, messages.tool_calls) with pgcrypto "
            "pgp_sym_encrypt (A-05); off by default so dev/tests keep working"
        ),
    )
    session_log_encryption_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SESSION_LOG_ENCRYPTION_KEY",
            "ORYA_SESSION_LOG_ENCRYPTION_KEY",
        ),
        description="Symmetric passphrase for pgp_sym_encrypt (>= 16 chars)",
    )
    session_log_projection_interval_s: float = Field(
        default=30.0,
        validation_alias=AliasChoices(
            "ORYA_SESSION_LOG_PROJECTION_INTERVAL_S",
            "SESSION_LOG_PROJECTION_INTERVAL_S",
        ),
        ge=0.0,
        description=(
            "Seconds between session-log projection passes; 0 disables the "
            "background worker (tests pin 0 so it cannot race monkeypatched "
            "projection helpers)"
        ),
    )
    # ALPHA: observability
    langsmith_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("LANGSMITH_API_KEY", "ORYA_LANGSMITH_API_KEY"),
    )
    otel_exporter_otlp_endpoint: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "ORYA_OTEL_EXPORTER_OTLP_ENDPOINT",
        ),
    )
    # ALPHA: prompt cache (A-19)
    llm_prompt_cache_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "LLM_PROMPT_CACHE_ENABLED",
            "ORYA_LLM_PROMPT_CACHE_ENABLED",
        ),
        description=(
            "Kill-switch: enable prompt caching with provider-native mechanisms "
            "(Anthropic cache_control: ephemeral, OpenAI automatic prompt caching, "
            "Gemini context caching); off by default for debugging"
        ),
    )
    llm_prompt_cache_ttl: int = Field(
        default=300,
        validation_alias=AliasChoices(
            "LLM_PROMPT_CACHE_TTL",
            "ORYA_LLM_PROMPT_CACHE_TTL",
        ),
        description="TTL for prompt cache entries in seconds (default: 300 = 5 min)",
    )
    llm_prompt_cache_max_size: int = Field(
        default=1000,
        validation_alias=AliasChoices(
            "LLM_PROMPT_CACHE_MAX_SIZE",
            "ORYA_LLM_PROMPT_CACHE_MAX_SIZE",
        ),
        description="Maximum number of cached prompt prefixes",
    )
    # PROD: context epoch (P-09)
    context_epoch_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "ORYA_CONTEXT_EPOCH_ENABLED",
            "CONTEXT_EPOCH_ENABLED",
        ),
        description=(
            "P-09: epoch-scoped invalidation of the stable prompt prefix "
            "(false = original build_system_prompt path)"
        ),
    )
    context_epoch_prompt_version: str = Field(
        default="v1",
        validation_alias=AliasChoices(
            "ORYA_CONTEXT_EPOCH_PROMPT_VERSION",
            "CONTEXT_EPOCH_PROMPT_VERSION",
        ),
        description="P-09: bump to force a new context epoch (prompt version)",
    )
    # ALPHA: connection pool (A-20)
    llm_pool_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "CONNECTION_POOL_ENABLED",
            "ORYA_CONNECTION_POOL_ENABLED",
            "ORYA_LLM_POOL_ENABLED",
        ),
        description=(
            "A-20: per-provider keepalive httpx pool for the LLM seam "
            "(off = stock per-model clients, no tcp.* span attributes)"
        ),
    )
    llm_pool_size: int = Field(
        default=4,
        ge=1,
        le=16,
        validation_alias=AliasChoices("LLM_POOL_SIZE", "ORYA_LLM_POOL_SIZE"),
        description="A-20: hot keepalive connections per provider (default 4, max 16)",
    )
    llm_pool_health_interval: int = Field(
        default=30,
        ge=0,
        validation_alias=AliasChoices(
            "LLM_POOL_HEALTH_INTERVAL",
            "ORYA_LLM_POOL_HEALTH_INTERVAL",
        ),
        description=(
            "A-20: seconds between connection health-check passes "
            "(0 disables the lifespan worker)"
        ),
    )
    # PRODUCTION: symbolic shortcut (P-21)
    symbolic_shortcut_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SYMBOLIC_SHORTCUT_ENABLED", "ORYA_SYMBOLIC_SHORTCUT_ENABLED"
        ),
        description=(
            "Kill-switch: detect deterministic rename/format/imports intents "
            "and bypass the executor LLM with a direct tool call (P-21); off "
            "by default so dev/tests keep the regular tri-model path"
        ),
    )
    symbolic_classifier_model: str = Field(
        default="claude-haiku-3.5",
        validation_alias=AliasChoices(
            "SYMBOLIC_CLASSIFIER_MODEL", "ORYA_SYMBOLIC_CLASSIFIER_MODEL"
        ),
        description="models.yaml alias for the P-21 LLM-mini fallback classifier",
    )
    symbolic_rename_max_files: int = Field(
        default=100,
        ge=1,
        validation_alias=AliasChoices(
            "SYMBOLIC_RENAME_MAX_FILES", "ORYA_SYMBOLIC_RENAME_MAX_FILES"
        ),
        description=(
            "P-21 LSP rename safety: a rename touching more than this many "
            "files requires human confirmation"
        ),
    )
    lsp_redis_reuse: bool = Field(
        default=False,
        validation_alias=AliasChoices("LSP_REDIS_REUSE", "ORYA_LSP_REDIS_REUSE"),
        description=(
            "P-31: cross-process LSP server reuse via Redis is FUTURE+ and "
            "currently a no-op; the misleading pid cache was removed"
        ),
    )
    # PRODUCTION: LSP expansion (P-32)
    lsp_max_servers: int = Field(
        default=6,
        ge=1,
        validation_alias=AliasChoices("LSP_MAX_SERVERS", "ORYA_LSP_MAX_SERVERS"),
        description=(
            "P-32: maximum simultaneously running LSP servers; exceeding it "
            "evicts the least recently used server (never the requested one)"
        ),
    )
    lsp_idle_timeout_s: float = Field(
        default=600.0,
        ge=0,
        validation_alias=AliasChoices("LSP_IDLE_TIMEOUT_S", "ORYA_LSP_IDLE_TIMEOUT_S"),
        description=(
            "P-32: shut down an LSP server after this many seconds without a "
            "request (0 disables idle reaping)"
        ),
    )
    lsp_server_check_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "LSP_SERVER_CHECK_ENABLED", "ORYA_LSP_SERVER_CHECK_ENABLED"
        ),
        description=(
            "P-32: detect LSP binaries in PATH at session start; missing ones "
            "degrade the language to read+grep instead of raising (kill-switch)"
        ),
    )
    lsp_disabled_languages: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LSP_DISABLED_LANGUAGES", "ORYA_LSP_DISABLED_LANGUAGES"
        ),
        description=(
            "P-32: comma-separated language keys to disable explicitly "
            "(e.g. 'cpp,swift'), independent of PATH detection"
        ),
    )
    # PRODUCTION: predictive planner (P-22)
    predictive_planner_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "PREDICTIVE_PLANNER_ENABLED", "ORYA_PREDICTIVE_PLANNER_ENABLED"
        ),
        description=(
            "Kill-switch: background predictive planner and Heat Cache warming "
            "(P-22); off by default so dev/tests never call a local model"
        ),
    )
    predictive_planner_model: str = Field(
        default="qwen-3b",
        validation_alias=AliasChoices(
            "PREDICTIVE_PLANNER_MODEL", "ORYA_PREDICTIVE_PLANNER_MODEL"
        ),
        description="models.yaml alias for the P-22 background prediction model",
    )
    predictive_planner_tick_s: float = Field(
        default=1.0,
        ge=0,
        validation_alias=AliasChoices(
            "PREDICTIVE_PLANNER_TICK_S", "ORYA_PREDICTIVE_PLANNER_TICK_S"
        ),
        description="P-22 seconds between background prediction ticks (0 disables)",
    )
    predictive_confidence_threshold: float = Field(
        default=0.6,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices(
            "PREDICTIVE_CONFIDENCE_THRESHOLD", "ORYA_PREDICTIVE_CONFIDENCE_THRESHOLD"
        ),
        description="P-22 minimum prediction confidence required to warm Heat Cache",
    )
    predictive_heat_ttl_s: float = Field(
        default=300.0,
        ge=0,
        validation_alias=AliasChoices(
            "PREDICTIVE_HEAT_TTL_S", "ORYA_PREDICTIVE_HEAT_TTL_S"
        ),
        description="P-22 Heat Cache entry TTL in seconds (0 = no expiry)",
    )
    predictive_false_positive_penalty: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices(
            "PREDICTIVE_FALSE_POSITIVE_PENALTY",
            "ORYA_PREDICTIVE_FALSE_POSITIVE_PENALTY",
        ),
        description="P-22 confidence multiplier applied after a prediction MISS",
    )
    predictive_dpo_interval: int = Field(
        default=100,
        ge=1,
        validation_alias=AliasChoices(
            "PREDICTIVE_DPO_INTERVAL", "ORYA_PREDICTIVE_DPO_INTERVAL"
        ),
        description="P-22 number of feedback pairs between in-process DPO updates",
    )
    # PRODUCTION: concurrent tester (P-24)
    concurrent_tester_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "CONCURRENT_TESTER_ENABLED", "ORYA_CONCURRENT_TESTER_ENABLED"
        ),
        description=(
            "Kill-switch: start the tester on an AST-validated partial diff and "
            "early-abort the executor (P-24); off by default so existing tri-model "
            "turns keep the sequential path"
        ),
    )
    concurrent_tester_max_diff_chars: int = Field(
        default=8000,
        ge=256,
        validation_alias=AliasChoices(
            "CONCURRENT_TESTER_MAX_DIFF_CHARS",
            "ORYA_CONCURRENT_TESTER_MAX_DIFF_CHARS",
        ),
        description="P-24 maximum characters of a streamed partial diff snapshot",
    )
    concurrent_tester_abort_ms: int = Field(
        default=100,
        ge=1,
        le=1000,
        validation_alias=AliasChoices(
            "CONCURRENT_TESTER_ABORT_MS", "ORYA_CONCURRENT_TESTER_ABORT_MS"
        ),
        description="P-24 maximum executor-stop delay after an early fail",
    )
    concurrent_tester_min_confidence: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices(
            "CONCURRENT_TESTER_MIN_CONFIDENCE",
            "ORYA_CONCURRENT_TESTER_MIN_CONFIDENCE",
        ),
        description="P-24 minimum partial-verdict confidence for an early abort",
    )
    sampler_proxy_url: str = Field(
        default="http://sampler-proxy:4321",
        validation_alias=AliasChoices("ORYA_SAMPLER_PROXY_URL"),
        description="URL of the sampler-proxy service (e.g., http://sampler-proxy:4321)",
    )
    # Langfuse OTLP export (A-15)
    langfuse_host: str | None = Field(
        default=None,
        validation_alias=AliasChoices("LANGFUSE_HOST", "ORYA_LANGFUSE_HOST"),
        description=(
            "A-15: OTLP ingest base — direct Langfuse (http://host:3000) or the "
            "sampler-proxy; spans POST to {host}/api/public/otel/v1/traces "
            "(the A-10 sampler-proxy accepts any path)"
        ),
    )
    langfuse_public_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "LANGFUSE_PUBLIC_KEY", "ORYA_LANGFUSE_PUBLIC_KEY"
        ),
        description="A-15: Langfuse public key (Basic auth username)",
    )
    langfuse_secret_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "LANGFUSE_SECRET_KEY", "ORYA_LANGFUSE_SECRET_KEY"
        ),
        description="A-15: Langfuse secret key (Basic auth password)",
    )
    langfuse_direct_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "LANGFUSE_DIRECT_URL", "ORYA_LANGFUSE_DIRECT_URL"
        ),
        description=(
            "A-15 fail-open fallback: retried once per batch when the primary "
            "export endpoint stays unreachable"
        ),
    )
    langfuse_export_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "ORYA_LANGFUSE_EXPORT_ENABLED", "LANGFUSE_EXPORT_ENABLED"
        ),
        description=(
            "A-15 kill-switch: export is effective only when this is true AND "
            "langfuse_host + both keys are set (auto-on when configured)"
        ),
    )
    # PROD: OriaHS (P-00) — the single source for both the direct client and
    # the oriahs-mcp wrapper. Env aliases keep the older names working.
    oriahs_url: str = Field(
        default="http://localhost:8000",
        validation_alias=AliasChoices(
            "ORIAHS_URL", "ORYA_ORIAHS_URL", "ORIAHS_BASE_URL"
        ),
    )
    oriahs_timeout_s: float = Field(
        default=30.0,
        validation_alias=AliasChoices(
            "ORIAHS_TIMEOUT_S", "ORYA_ORIAHS_TIMEOUT_S", "ORIAHS_TIMEOUT"
        ),
    )
    oriahs_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ORIAHS_TOKEN", "ORYA_ORIAHS_TOKEN"),
    )
    oriahs_tenant_id: str = Field(
        default="11111111-1111-1111-1111-111111111111",
        validation_alias=AliasChoices("ORYA_ORIAHS_TENANT_ID", "ORIAHS_TENANT_ID"),
    )
    oriahs_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_ORIAHS_ENABLED", "ORIAHS_ENABLED"),
    )
    oriahs_fallback_message: str = "service unavailable, use grep"
    # PROD: oriahs_search contract knobs (P-01) — single source of truth for
    # the tool, the MCP facade schema and the backend request. Legacy
    # ORIAHS_SEARCH_* names remain working as validation aliases.
    oriahs_search_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "ORYA_ORIAHS_SEARCH_ENABLED", "ORIAHS_SEARCH_ENABLED"
        ),
    )
    oriahs_search_top_k_default: int = Field(
        default=20,
        ge=1,
        validation_alias=AliasChoices(
            "ORYA_ORIAHS_SEARCH_TOP_K_DEFAULT", "ORIAHS_SEARCH_DEFAULT_TOP_K"
        ),
    )
    oriahs_search_top_k_max: int = Field(
        default=100,
        ge=1,
        validation_alias=AliasChoices(
            "ORYA_ORIAHS_SEARCH_TOP_K_MAX", "ORIAHS_SEARCH_MAX_RESULTS"
        ),
    )
    oriahs_search_cache_ttl_s: int = Field(
        default=3600,
        ge=0,
        validation_alias=AliasChoices(
            "ORYA_ORIAHS_SEARCH_CACHE_TTL_S", "ORIAHS_SEARCH_CACHE_TTL"
        ),
    )
    oriahs_search_rerank: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_ORIAHS_SEARCH_RERANK"),
    )
    oriahs_search_fusion: str = Field(
        default="rrf",
        validation_alias=AliasChoices("ORYA_ORIAHS_SEARCH_FUSION"),
    )
    oriahs_search_explain: bool = Field(
        default=False,
        validation_alias=AliasChoices("ORYA_ORIAHS_SEARCH_EXPLAIN"),
    )

    # --- RerankPolicy (P-25) -------------------------------------------------
    rerank_policy_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_RERANK_POLICY_ENABLED"),
        description=(
            "P-25: policy-driven rerank skip + fallback chain; disabled keeps "
            "the legacy always-on OriaHS rerank path untouched"
        ),
    )
    rerank_short_query_max_words: int = Field(
        default=3,
        ge=1,
        validation_alias=AliasChoices("ORYA_RERANK_SHORT_QUERY_MAX_WORDS"),
        description="P-25: queries with fewer words skip rerank (short_query)",
    )
    rerank_top_k_pre: int = Field(
        default=20,
        ge=1,
        validation_alias=AliasChoices("ORYA_RERANK_TOP_K_PRE"),
        description="P-25: candidate depth before cross-encoder rerank",
    )
    rerank_top_k_post: int = Field(
        default=8,
        ge=1,
        validation_alias=AliasChoices("ORYA_RERANK_TOP_K_POST"),
        description="P-25: result depth after cross-encoder rerank",
    )
    rerank_cache_max_entries: int = Field(
        default=1000,
        ge=1,
        validation_alias=AliasChoices("ORYA_RERANK_CACHE_MAX_ENTRIES"),
        description="P-25: decision LRU capacity; thread-safe eviction",
    )
    rerank_cache_ttl_seconds: float = Field(
        default=300.0,
        ge=0.0,
        validation_alias=AliasChoices("ORYA_RERANK_CACHE_TTL_SECONDS"),
        description="P-25: decision LRU TTL in seconds (5 minutes by default)",
    )

    # PROD: oriahs_index contract knobs (P-02) — same single-source-of-truth
    # pattern as P-01. Legacy ORIAHS_INDEX_* names remain working aliases.
    oriahs_index_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "ORYA_ORIAHS_INDEX_ENABLED", "ORIAHS_INDEX_ENABLED"
        ),
    )
    oriahs_index_debounce_s: float = Field(
        default=5.0,
        ge=0,
        validation_alias=AliasChoices("ORYA_ORIAHS_INDEX_DEBOUNCE_S"),
    )
    oriahs_index_cache_ttl_s: int = Field(
        default=3600,
        ge=0,
        validation_alias=AliasChoices(
            "ORYA_ORIAHS_INDEX_CACHE_TTL_S", "ORIAHS_INDEX_CACHE_TTL"
        ),
    )
    # PROD: code chunker knobs (P-03) — AST-aware chunks for OriaHS indexing.
    code_chunker_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_CODE_CHUNKER_ENABLED"),
    )
    code_chunker_cache_ttl_s: int = Field(
        default=3600,
        ge=0,
        validation_alias=AliasChoices("ORYA_CODE_CHUNKER_CACHE_TTL_S"),
    )
    # PROD: wait-for-index / delete knobs (P-04) — same single-source-of-truth
    # pattern as P-01/P-02. The delete hook is kill-switched separately from
    # the tool so operators can keep manual deletes while disabling the
    # automatic bash `rm` cleanup.
    oriahs_wait_index_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_ORIAHS_WAIT_INDEX_ENABLED"),
    )
    oriahs_wait_poll_interval_s: float = Field(
        default=0.5,
        ge=0.05,
        validation_alias=AliasChoices("ORYA_ORIAHS_WAIT_POLL_INTERVAL_S"),
    )
    oriahs_wait_timeout_s: float = Field(
        default=60.0,
        gt=0,
        validation_alias=AliasChoices("ORYA_ORIAHS_WAIT_TIMEOUT_S"),
    )
    oriahs_delete_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_ORIAHS_DELETE_ENABLED"),
    )
    oriahs_delete_on_rm_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_ORIAHS_DELETE_ON_RM_ENABLED"),
    )
    oriahs_docid_cache_ttl_s: int = Field(
        default=3600,
        ge=0,
        validation_alias=AliasChoices("ORYA_ORIAHS_DOCID_CACHE_TTL_S"),
    )
    # PROD: git-aware full reindex knobs (P-05) — same single-source-of-truth
    # pattern as P-01..P-04. Batch size drives both asyncio.gather windows and
    # the granularity of progress checkpoints.
    reindex_codebase_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_REINDEX_CODEBASE_ENABLED"),
    )
    reindex_batch_size: int = Field(
        default=10,
        ge=1,
        validation_alias=AliasChoices("ORYA_REINDEX_BATCH_SIZE"),
    )
    reindex_history_depth: int = Field(
        default=1,
        ge=1,
        validation_alias=AliasChoices("ORYA_REINDEX_HISTORY_DEPTH"),
    )
    reindex_resume_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_REINDEX_RESUME_ENABLED"),
    )
    reindex_state_cache_ttl_s: int = Field(
        default=86400,
        ge=0,
        validation_alias=AliasChoices("ORYA_REINDEX_STATE_CACHE_TTL_S"),
    )
    # PROD: oriahs-mcp facade client (P-00) — env names are the historical ones.
    mcp_server_url: str = Field(
        default="http://localhost:8765",
        validation_alias=AliasChoices("MCP_SERVER_URL", "ORYA_MCP_SERVER_URL"),
    )
    mcp_auth_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("MCP_AUTH_TOKEN", "ORYA_MCP_AUTH_TOKEN"),
    )
    mcp_timeout_s: float = Field(
        default=10.0,
        validation_alias=AliasChoices("MCP_TIMEOUT", "ORYA_MCP_TIMEOUT_S"),
    )
    mcp_max_retries: int = Field(
        default=3,
        validation_alias=AliasChoices("MCP_MAX_RETRIES", "ORYA_MCP_MAX_RETRIES"),
    )
    # P-28: external MCP servers (V2 client); the legacy facade is untouched.
    mcp_client_v2_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_MCP_CLIENT_V2", "MCP_CLIENT_V2"),
        description="Kill-switch: false disables external MCP servers (P-28).",
    )
    mcp_servers_json: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_MCP_SERVERS"),
        description="JSON registry override for external MCP servers (P-28).",
    )
    mcp_config_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_MCP_CONFIG_PATH"),
        description="MCP registry path (default ~/.orya/mcp.json, P-28).",
    )
    # P-29: OAuth, trace propagation, circuit breaker and tool-call limits.
    mcp_oauth_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_MCP_OAUTH_ENABLED"),
        description="Kill-switch: disable MCP OAuth 2.1 for HTTP servers (P-29).",
    )
    mcp_oauth_token_store: str = Field(
        default="~/.orya/mcp_tokens.json",
        validation_alias=AliasChoices("ORYA_MCP_OAUTH_TOKEN_STORE"),
        description="Local JSON file for MCP OAuth tokens, mode 0600 (P-29).",
    )
    mcp_oauth_redirect_port: int = Field(
        default=8765,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("ORYA_MCP_OAUTH_REDIRECT_PORT"),
        description="Loopback callback port for MCP OAuth PKCE (P-29).",
    )
    mcp_oauth_timeout_s: float = Field(
        default=300.0,
        gt=0,
        validation_alias=AliasChoices("ORYA_MCP_OAUTH_TIMEOUT_S"),
        description="OAuth flow timeout for HTTP MCP servers (P-29).",
    )
    mcp_tool_timeout_s: float = Field(
        default=30.0,
        gt=0,
        validation_alias=AliasChoices("ORYA_MCP_TOOL_TIMEOUT_S"),
        description="Default per-tool MCP call timeout in seconds (P-29).",
    )
    mcp_call_max_attempts: int = Field(
        default=2,
        ge=1,
        validation_alias=AliasChoices("ORYA_MCP_CALL_MAX_ATTEMPTS"),
        description="Max attempts for retryable MCP network errors (P-29).",
    )
    mcp_circuit_breaker_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_MCP_CIRCUIT_BREAKER_ENABLED"),
        description="Kill-switch: per-server MCP circuit breaker (P-29).",
    )
    mcp_circuit_failures: int = Field(
        default=5,
        ge=1,
        validation_alias=AliasChoices("ORYA_MCP_CIRCUIT_FAILURES"),
        description="Consecutive failures before an MCP server is opened (P-29).",
    )
    mcp_circuit_open_s: float = Field(
        default=60.0,
        gt=0,
        validation_alias=AliasChoices("ORYA_MCP_CIRCUIT_OPEN_S"),
        description="Seconds an MCP circuit stays open before a probe (P-29).",
    )
    mcp_max_payload_bytes: int = Field(
        default=5 * 1024 * 1024,
        ge=1,
        validation_alias=AliasChoices("ORYA_MCP_MAX_PAYLOAD_BYTES"),
        description="Max MCP tool-result payload in bytes (P-29).",
    )
    mcp_max_tools_per_server: int = Field(
        default=200,
        ge=1,
        validation_alias=AliasChoices("ORYA_MCP_MAX_TOOLS"),
        description="Max tools accepted from one MCP server (P-29).",
    )
    # BETA: UI ports (M-15: chainlit on 8001 — 8000 is the API server)
    chainlit_port: int = Field(
        default=8001,
        validation_alias=AliasChoices("CHAINLIT_PORT", "ORYA_CHAINLIT_PORT"),
    )
    nextjs_port: int = Field(
        default=3000,
        validation_alias=AliasChoices("NEXTJS_PORT", "ORYA_NEXTJS_PORT"),
    )
    # GitHub Actions hybrid mode
    github_actions_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "GITHUB_ACTIONS_ENABLED", "ORYA_GITHUB_ACTIONS_ENABLED"
        ),
        description="Enable GitHub Actions hybrid mode monitoring and runner switching",
    )
    local_runners_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "LOCAL_RUNNERS_ENABLED", "ORYA_LOCAL_RUNNERS_ENABLED"
        ),
        description="Enable local runner infrastructure for hybrid mode",
    )
    github_actions_default_minutes: int = Field(
        default=2000,
        validation_alias=AliasChoices(
            "GITHUB_ACTIONS_DEFAULT_MINUTES", "ORYA_GITHUB_ACTIONS_DEFAULT_MINUTES"
        ),
        description="Default free minutes per month for GitHub Actions",
    )
    github_actions_switch_threshold: float = Field(
        default=0.9,
        ge=0.5,
        le=1.0,
        validation_alias=AliasChoices(
            "GITHUB_ACTIONS_SWITCH_THRESHOLD", "ORYA_GITHUB_ACTIONS_SWITCH_THRESHOLD"
        ),
        description="Threshold for switching to local runners (0.5-1.0)",
    )
    github_actions_health_interval: int = Field(
        default=30,
        ge=10,
        le=300,
        validation_alias=AliasChoices(
            "GITHUB_ACTIONS_HEALTH_INTERVAL", "ORYA_GITHUB_ACTIONS_HEALTH_INTERVAL"
        ),
        description="Health check interval for local runners in seconds",
    )
    github_actions_workflows: list[dict[str, Any]] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "GITHUB_ACTIONS_WORKFLOWS", "ORYA_GITHUB_ACTIONS_WORKFLOWS"
        ),
        description="List of workflows to monitor with their budgets",
    )

    # --- AGENTS.md loader (P-27) --------------------------------------------
    agents_md_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_ENABLED"),
        description="P-27: load AGENTS.md instructions into the system prompt",
    )
    agents_md_global_dir: Path = Field(
        default=Path.home() / ".orya" / "agents",
        validation_alias=AliasChoices("ORYA_AGENTS_MD_GLOBAL_DIR"),
        description="P-27: global instruction directory (trusted source)",
    )
    agents_md_filenames: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["AGENTS.md", "AGENT.md", "CLAUDE.md"],
        validation_alias=AliasChoices("ORYA_AGENTS_MD_FILENAMES"),
        description="P-27: protected instruction filenames in discovery order",
    )
    agents_md_instruction_globs: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_INSTRUCTION_GLOBS"),
        description="P-27: extra instruction globs (~, absolute or workspace-relative)",
    )
    agents_md_max_file_bytes: int = Field(
        default=262_144,
        ge=1,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_MAX_FILE_BYTES"),
        description="P-27: per-file read budget (256 KB)",
    )
    agents_md_max_total_bytes: int = Field(
        default=1_048_576,
        ge=1,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_MAX_TOTAL_BYTES"),
        description="P-27: total injected instruction budget (1 MB)",
    )
    agents_md_reference_max_depth: int = Field(
        default=5,
        ge=1,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_REFERENCE_MAX_DEPTH"),
        description="P-27: maximum @file nesting depth",
    )
    agents_md_shell_timeout_s: float = Field(
        default=5.0,
        gt=0,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_SHELL_TIMEOUT_S"),
        description="P-27: timeout of trusted !`shell` substitutions",
    )
    agents_md_shell_output_max_bytes: int = Field(
        default=4_096,
        ge=1,
        validation_alias=AliasChoices("ORYA_AGENTS_MD_SHELL_OUTPUT_MAX_BYTES"),
        description="P-27: output cap of trusted !`shell` substitutions",
    )

    # P-33: web tools. Env-only knobs (no ~/.orya/config.yaml fallback).
    web_search_provider: str = Field(
        default="duckduckgo",
        validation_alias=AliasChoices("ORYA_WEB_SEARCH_PROVIDER"),
        description="Web search provider: tavily|brave|serper|duckduckgo (P-33).",
    )
    web_search_tavily_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_TAVILY_API_KEY", "TAVILY_API_KEY"),
        description="P-33: Tavily search API key (missing -> duckduckgo fallback).",
    )
    web_search_brave_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_BRAVE_API_KEY", "BRAVE_API_KEY"),
        description="P-33: Brave search API key (missing -> duckduckgo fallback).",
    )
    web_search_serper_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ORYA_SERPER_API_KEY", "SERPER_API_KEY"),
        description="P-33: Serper search API key (missing -> duckduckgo fallback).",
    )
    web_fetch_allowlist: str = Field(
        default="",
        validation_alias=AliasChoices("ORYA_WEB_FETCH_ALLOWLIST"),
        description="P-33: CSV/JSON of hosts fetchable without approval (empty = all).",
    )

    # P-34: planning/todo + generic subagents. Env-only knobs.
    subagents_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ORYA_SUBAGENTS_ENABLED"),
        description="P-34: kill-switch for generic subagent delegation.",
    )
    subagent_max_cost_usd: float = Field(
        default=0.05,
        gt=0,
        validation_alias=AliasChoices("ORYA_SUBAGENT_MAX_COST_USD"),
        description="P-34: per-subagent USD cost cap (over cap -> degrade, no raise).",
    )
    subagent_max_parallel: int = Field(
        default=4,
        ge=1,
        le=8,
        validation_alias=AliasChoices("ORYA_SUBAGENT_MAX_PARALLEL"),
        description="P-34: max concurrent subagents (asyncio.Semaphore; default 4).",
    )
    subagent_allowed_tools: str = Field(
        default="",
        validation_alias=AliasChoices("ORYA_SUBAGENT_ALLOWED_TOOLS"),
        description=(
            "P-34: CSV/JSON of extra tools allowed inside subagents "
            "(still permission-gated; empty = read-only subset)."
        ),
    )
    todo_max_items: int = Field(
        default=50,
        ge=1,
        le=200,
        validation_alias=AliasChoices("ORYA_TODO_MAX_ITEMS"),
        description="P-34: maximum number of todo entries kept per session.",
    )
    pkg_pip_index_urls: str = Field(
        default="",
        validation_alias=AliasChoices("ORYA_PKG_PIP_INDEX_URLS"),
        description=(
            "P-37: CSV/JSON of https package indexes for pip/uv install "
            "(empty = ecosystem default)."
        ),
    )
    pkg_npm_registries: str = Field(
        default="",
        validation_alias=AliasChoices("ORYA_PKG_NPM_REGISTRIES"),
        description=(
            "P-37: CSV/JSON of https npm registries (empty = ecosystem default)."
        ),
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )

    @field_validator(
        "memory_dir",
        "permissions_path",
        "sessions_dir",
        "backup_dir",
        "backup_memory_l1_db",
        "ui_settings_path",
        "agents_md_global_dir",
        mode="before",
    )
    @classmethod
    def _expand_paths(cls, value: Any) -> Any:
        """Expand ``~`` in path fields (env values arrive as plain strings)."""
        if isinstance(value, str):
            return Path(value).expanduser()
        return value

    @field_validator(
        "agents_md_filenames", "agents_md_instruction_globs", mode="before"
    )
    @classmethod
    def _parse_agents_md_lists(cls, value: Any) -> Any:
        """Accept CSV/JSON strings for P-27 list settings."""
        if isinstance(value, str):
            return parse_env_list(value)
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        """Uppercase and allow-list LOG_LEVEL (A-12: typo'd levels fail fast)."""
        if isinstance(value, str):
            text = value.strip().upper()
            if text and text not in _ALLOWED_LOG_LEVELS:
                raise ValueError(
                    f"LOG_LEVEL must be one of {sorted(_ALLOWED_LOG_LEVELS)}"
                )
            return text
        return value

    @field_validator("auth_secret_key")
    @classmethod
    def _validate_auth_secret(cls, value: SecretStr | None) -> SecretStr | None:
        """Reject weak JWT secrets (A-00: HS256 secret >= 32 chars, never plain)."""
        if value is not None:
            raw = value.get_secret_value()
            if raw and len(raw) < 32:
                raise ValueError("AUTH_SECRET_KEY must be at least 32 characters")
        return value

    @field_validator("session_log_encryption_key")
    @classmethod
    def _validate_session_log_encryption_key(
        cls, value: SecretStr | None
    ) -> SecretStr | None:
        """Reject weak session-log encryption keys (A-05: >= 16 chars)."""
        if value is not None:
            raw = value.get_secret_value()
            if raw and len(raw) < 16:
                raise ValueError(
                    "SESSION_LOG_ENCRYPTION_KEY must be at least 16 characters"
                )
        return value

    @model_validator(mode="after")
    def _require_secret_when_auth_enabled(self) -> Settings:
        """Fail fast: enforcing JWT without a signing secret is a misconfiguration."""
        if self.auth_enabled and self.auth_secret_key is None:
            raise ValueError("AUTH_ENABLED=true requires AUTH_SECRET_KEY")
        return self

    @model_validator(mode="after")
    def _require_key_when_session_log_encryption_enabled(self) -> Settings:
        """Fail fast: encrypting the session log without a key is a misconfiguration."""
        if (
            self.session_log_encryption_enabled
            and self.session_log_encryption_key is None
        ):
            raise ValueError(
                "SESSION_LOG_ENCRYPTION_ENABLED=true requires SESSION_LOG_ENCRYPTION_KEY"
            )
        return self

    @model_validator(mode="after")
    def _require_prod_safe_settings(self) -> Settings:
        """A-12 fail-fast: ``ORYA_ENV=prod`` rejects dev-default safety knobs.

        Critical checklist items (auth, rate-limit, CORS) block startup with a
        single aggregated error; softer items surface via :meth:`prod_warnings`.
        """
        if self.app_env != "prod":
            return self
        problems: list[str] = []
        if not self.auth_enabled:
            problems.append("AUTH_ENABLED=true (Bearer-JWT enforcement is off)")
        if not self.rate_limit_enabled:
            problems.append(
                "ORYA_RATE_LIMIT_ENABLED=true (per-user rate limiting is off)"
            )
        if "*" in self.cors_origin_list:
            problems.append("CORS_ORIGINS=<ui origins> (wildcard * is dev-only)")
        if problems:
            raise ValueError(
                "ORYA_ENV=prod requires production-safe settings — fix: "
                + "; ".join(problems)
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        """``cors_origins`` as a list (CSV ``a,b`` or JSON ``["a","b"]``)."""
        return parse_env_list(self.cors_origins)

    @property
    def auth_public_path_list(self) -> list[str]:
        """``auth_public_paths`` as a list of path prefixes."""
        return parse_env_list(self.auth_public_paths)

    @property
    def rate_limit_trusted_list(self) -> list[str]:
        """``rate_limit_trusted_clients`` as a list of user ids / client IPs."""
        return parse_env_list(self.rate_limit_trusted_clients)

    @property
    def web_fetch_allowlist_list(self) -> list[str]:
        """P-33: normalized ``web_fetch_allowlist`` hosts (empty = unrestricted)."""
        return [
            host.lower().removeprefix("*.").rstrip(".")
            for host in parse_env_list(self.web_fetch_allowlist)
        ]

    @property
    def subagent_allowed_tools_list(self) -> list[str]:
        """P-34: extra tools allowed inside subagents (empty = read-only subset)."""
        return parse_env_list(self.subagent_allowed_tools)

    @property
    def pkg_pip_index_urls_list(self) -> list[str]:
        """P-37: configured pip/uv index URLs (empty = ecosystem default)."""
        return parse_env_list(self.pkg_pip_index_urls)

    @property
    def pkg_npm_registries_list(self) -> list[str]:
        """P-37: configured npm registries (empty = ecosystem default)."""
        return parse_env_list(self.pkg_npm_registries)

    def prod_warnings(self) -> list[str]:
        """Non-fatal production-readiness notes (A-12; ``orya config check``).

        Returns [] outside ``app_env="prod"`` — dev keeps kill-switch defaults.
        """
        if self.app_env != "prod":
            return []
        warnings: list[str] = []
        if not self.session_log_encryption_enabled:
            warnings.append(
                "ORYA_SESSION_LOG_ENCRYPTION_ENABLED is off — session-log "
                "messages.content/tool_calls are stored in plaintext (A-05)"
            )
        if self.permission_policy == "auto" and not self.sandbox_enabled:
            warnings.append(
                "ORYA_PERMISSION_POLICY=auto requires ORYA_SANDBOX_ENABLED=true — "
                "auto mode is only allowed inside a sandbox (P-08)"
            )
        if self.chaos_enabled:
            warnings.append(
                "ORYA_CHAOS_ENABLED=true injects runtime faults — chaos drills "
                "must run in non-prod only (P-12)"
            )
        if not self.backup_enabled:
            warnings.append(
                "ORYA_BACKUP_ENABLED is off — no P-13 backups will be created"
            )
        if not self.backup_s3_enabled:
            warnings.append(
                "ORYA_BACKUP_S3_ENABLED is off — P-13 archives stay local; "
                "off-site retention needs S3 credentials"
            )
        for name, url in (
            ("DATABASE_URL", self.database_url),
            ("REDIS_URL", self.redis_url),
        ):
            host = _url_host(url)
            if host in _LOCALHOSTS:
                warnings.append(
                    f"{name} points at {host} — acceptable for single-host "
                    "deploys, set an explicit remote URL for multi-host prod"
                )
        return warnings


def parse_env_list(value: str) -> list[str]:
    """Split a list-typed env value: JSON array if it looks like one, else CSV."""
    text = value.strip()
    if not text:
        return []
    if text.startswith("["):
        parsed = json.loads(text)
        return [str(item).strip() for item in parsed if str(item).strip()]
    return [part.strip() for part in text.split(",") if part.strip()]


def _url_host(url: str) -> str:
    """Hostname of a connection URL ("" when absent/unparsable)."""
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def user_config_path() -> Path:
    """Path of the per-user config file (``ORYA_CONFIG_PATH`` override)."""
    override = os.environ.get("ORYA_CONFIG_PATH")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".orya" / "config.yaml"


def _expand_env_vars(value: Any) -> Any:
    """Recursively expand ``${ENV_VAR}`` references in strings."""

    if isinstance(value, str):

        def repl(match: re.Match[str]) -> str:
            return os.environ.get(match.group(1), match.group(0))

        return ENV_VAR_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env_vars(v) for v in value]
    return value


def load_user_config() -> dict:
    """Load ``~/.orya/config.yaml`` (raw, without env expansion). Missing -> {}."""
    path = user_config_path()
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a YAML mapping")
    return data


def load_expanded_user_config() -> dict:
    """Load user config with ``${ENV_VAR}`` placeholders substituted."""
    return _expand_env_vars(load_user_config())


def llm_block(config: dict | None = None) -> dict:
    """Return the ``llm:`` section of the user config (expanded)."""
    if config is None:
        config = load_expanded_user_config()
    block = config.get("llm")
    return block if isinstance(block, dict) else {}


def provider_block(provider: str, config: dict | None = None) -> dict:
    """Return ``llm.providers.{provider}:`` from the user config (expanded)."""
    block = llm_block(config)
    providers = block.get("providers")
    if not isinstance(providers, dict):
        return {}
    entry = providers.get(provider)
    return entry if isinstance(entry, dict) else {}


def tiered_router_block(config: dict | None = None) -> dict:
    """Return the ``tiered_router:`` section of the user config (expanded)."""
    if config is None:
        config = load_expanded_user_config()
    block = config.get("tiered_router")
    return block if isinstance(block, dict) else {}


def tournament_block(config: dict | None = None) -> dict:
    """Return the ``tournament:`` section of the user config (expanded, P-23)."""
    if config is None:
        config = load_expanded_user_config()
    block = config.get("tournament")
    return block if isinstance(block, dict) else {}


def tenants_block(config: dict | None = None) -> dict:
    """Return the ``tenants:`` section of the user config (expanded)."""
    if config is None:
        config = load_expanded_user_config()
    block = config.get("tenants")
    return block if isinstance(block, dict) else {}


def experiments_block(config: dict | None = None) -> dict:
    """Return the ``experiments:`` section of the user config (expanded)."""
    if config is None:
        config = load_expanded_user_config()
    block = config.get("experiments")
    return block if isinstance(block, dict) else {}


def llm_migration_block(config: dict | None = None) -> dict:
    """Return the ``llm_migration:`` section of the user config (expanded)."""
    if config is None:
        config = load_expanded_user_config()
    block = config.get("llm_migration")
    return block if isinstance(block, dict) else {}


def is_unresolved(value: str | None) -> bool:
    """True if value is missing or still contains an unresolved ``${VAR}``."""
    if not value:
        return True
    return bool(ENV_VAR_PATTERN.search(value))


def _dig(data: dict, path: tuple[str, ...]) -> Any:
    """Nested dict lookup; None when any level is missing."""
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _dotenv_only_differs(field: str) -> bool:
    """True when the field's value differs between env-only and env+.env."""
    env_only = Settings(_env_file=None)
    with_dotenv = Settings()
    return getattr(with_dotenv, field) != getattr(env_only, field)


_settings_lock = threading.RLock()
_settings_singleton: Settings | None = None


def _build_settings() -> Settings:
    """Construct the effective Settings (env > .env > user config > defaults)."""
    base = Settings()
    yaml_cfg = load_expanded_user_config()

    overrides: dict[str, Any] = {}
    for field, (env_names, yaml_path) in _YAML_FALLBACKS.items():
        if any(name in os.environ for name in env_names):
            continue
        if _dotenv_only_differs(field):
            continue
        yaml_value = _dig(yaml_cfg, yaml_path)
        if yaml_value is not None and yaml_value != "":
            overrides[field] = yaml_value

    if not overrides:
        return base
    return Settings(**overrides)


def get_settings() -> Settings:
    """Return the application settings singleton.

    Env vars / ``.env`` win; ``~/.orya/config.yaml`` fills fields that were
    not explicitly configured through the environment.

    The lock serialises construction with :func:`clear_settings_cache`: an
    in-flight build can no longer repopulate the cache after a clear, which
    used to leak stale settings across tests (background workers call this
    while test fixtures flip env vars).
    """
    global _settings_singleton
    settings = _settings_singleton
    if settings is not None:
        return settings
    with _settings_lock:
        if _settings_singleton is None:
            _settings_singleton = _build_settings()
        return _settings_singleton


def clear_settings_cache() -> None:
    """Drop the settings singleton (used by tests that mutate the env)."""
    global _settings_singleton
    with _settings_lock:
        _settings_singleton = None


def __getattr__(name: str) -> Any:
    """Lazy module-level ``settings`` attribute (PEP 562).

    Enables ``from app.core.config import settings`` without binding a stale
    instance at import time.
    """
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
