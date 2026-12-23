"""Unit tests for M-02 — app.core.config Settings + yaml fallback merge."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr, ValidationError

from app.core.config import (
    Settings,
    clear_settings_cache,
    get_settings,
    is_unresolved,
    llm_block,
    load_expanded_user_config,
    provider_block,
    user_config_path,
)

# Env vars that must never leak from the developer machine / CI into tests.
_MANAGED_ENV_VARS = frozenset(
    {
        "DATABASE_URL",
        "REDIS_URL",
        "LOG_LEVEL",
        "PERMISSION_POLICY",
        "DATABASE_POOL_SIZE",
        "DATABASE_MAX_OVERFLOW",
        "AUTH_SECRET_KEY",
        "AUTH_ALGORITHM",
        "AUTH_ENABLED",
        "AUTH_TOKEN_TTL_S",
        "AUTH_PUBLIC_PATHS",
        "CORS_ORIGINS",
        "LANGSMITH_API_KEY",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "LANGFUSE_HOST",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_DIRECT_URL",
        "LANGFUSE_EXPORT_ENABLED",
        "ORIAHS_URL",
        "ORIAHS_TIMEOUT_S",
        "CHAINLIT_PORT",
        "NEXTJS_PORT",
        "SYMBOLIC_SHORTCUT_ENABLED",
        "SYMBOLIC_CLASSIFIER_MODEL",
        "SYMBOLIC_RENAME_MAX_FILES",
        "LSP_MAX_SERVERS",
        "LSP_IDLE_TIMEOUT_S",
        "LSP_SERVER_CHECK_ENABLED",
        "LSP_DISABLED_LANGUAGES",
        "PREDICTIVE_PLANNER_ENABLED",
        "PREDICTIVE_PLANNER_MODEL",
        "PREDICTIVE_PLANNER_TICK_S",
        "PREDICTIVE_CONFIDENCE_THRESHOLD",
        "PREDICTIVE_HEAT_TTL_S",
        "PREDICTIVE_FALSE_POSITIVE_PENALTY",
        "PREDICTIVE_DPO_INTERVAL",
        "TAVILY_API_KEY",
        "BRAVE_API_KEY",
        "SERPER_API_KEY",
    }
)


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox every test: no inherited env, no repo .env, temp config.yaml."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # ignore any project-root .env
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


def _write_config(data: dict, tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


# --- defaults ------------------------------------------------------------


def test_defaults():
    s = get_settings()
    assert s.llm_provider == "anthropic"
    assert s.llm_model == "claude-sonnet-3.5"
    assert s.llm_api_key is None
    assert s.llm_base_url is None
    assert s.llm_temperature == 0.0
    assert s.llm_max_tokens == 8192
    assert s.llm_timeout_s == 120.0
    assert s.database_url == (
        "postgresql://orya:orya_password@localhost:5432/orya_sessions"
    )
    assert s.database_pool_size == 5
    assert s.database_max_overflow == 10
    assert s.redis_url == "redis://localhost:6379"
    assert s.permission_policy == "strict"
    assert s.recursion_limit == 100
    assert s.agent_soft_stop_enabled is True
    assert s.agent_finalize_reserve == 4
    assert s.doom_loop_threshold == 3
    assert s.doom_loop_action == "ask"
    # Failure recovery (M-28)
    assert s.recovery_max_rounds == 3
    assert s.recovery_variants == 5
    assert s.llm_retry_attempts == 3
    assert s.llm_retry_backoff_seconds == 1.0
    assert s.context_max_tokens == 120_000
    assert s.log_level == "INFO"
    assert s.memory_dir == Path.home() / ".orya" / "memory"
    assert s.pkg_pip_index_urls_list == []
    assert s.pkg_npm_registries_list == []
    assert s.memory_compact_interval_s == 86400  # M-27 periodic compaction
    assert s.sessions_dir == Path.home() / ".orya" / "sessions"
    # UI (M-17/M-24)
    assert s.api_url == "http://127.0.0.1:8000"
    assert s.ui_settings_path == Path.home() / ".orya" / "settings.json"
    # Future-phase placeholders
    assert s.auth_algorithm == "HS256"
    assert s.oriahs_timeout_s == 30.0
    assert s.rerank_policy_enabled is True  # P-25
    assert s.rerank_short_query_max_words == 3
    assert s.rerank_top_k_pre == 20
    assert s.rerank_top_k_post == 8
    assert s.rerank_cache_max_entries == 1000
    assert s.rerank_cache_ttl_seconds == 300.0
    assert s.chainlit_port == 8001
    assert s.nextjs_port == 3000
    # P-34: planning + generic subagents
    assert s.subagents_enabled is True
    assert s.subagent_max_cost_usd == 0.05
    assert s.subagent_max_parallel == 4
    assert s.subagent_allowed_tools_list == []
    assert s.todo_max_items == 50


def test_p34_subagent_env_overrides(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_SUBAGENTS_ENABLED", "false")
    monkeypatch.setenv("ORYA_SUBAGENT_MAX_COST_USD", "0.25")
    monkeypatch.setenv("ORYA_SUBAGENT_MAX_PARALLEL", "2")
    monkeypatch.setenv("ORYA_SUBAGENT_ALLOWED_TOOLS", "git,read")
    monkeypatch.setenv("ORYA_TODO_MAX_ITEMS", "12")
    clear_settings_cache()
    s = get_settings()
    assert s.subagents_enabled is False
    assert s.subagent_max_cost_usd == 0.25
    assert s.subagent_max_parallel == 2
    assert s.subagent_allowed_tools_list == ["git", "read"]
    assert s.todo_max_items == 12


def test_rerank_p25_env_overrides(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_RERANK_POLICY_ENABLED", "false")
    monkeypatch.setenv("ORYA_RERANK_SHORT_QUERY_MAX_WORDS", "5")
    monkeypatch.setenv("ORYA_RERANK_TOP_K_PRE", "30")
    monkeypatch.setenv("ORYA_RERANK_TOP_K_POST", "12")
    monkeypatch.setenv("ORYA_RERANK_CACHE_MAX_ENTRIES", "50")
    monkeypatch.setenv("ORYA_RERANK_CACHE_TTL_SECONDS", "60")
    clear_settings_cache()
    s = get_settings()
    assert s.rerank_policy_enabled is False
    assert s.rerank_short_query_max_words == 5
    assert s.rerank_top_k_pre == 30
    assert s.rerank_top_k_post == 12
    assert s.rerank_cache_max_entries == 50
    assert s.rerank_cache_ttl_seconds == 60.0


def test_rerank_p25_yaml_fallback(tmp_path: Path):
    _write_config(
        {
            "rerank_policy": {
                "enabled": False,
                "short_query_max_words": 4,
                "top_k_pre": 25,
                "top_k_post": 10,
                "cache_max_entries": 64,
                "cache_ttl_seconds": 120,
            }
        },
        tmp_path,
    )
    s = get_settings()
    assert s.rerank_policy_enabled is False
    assert s.rerank_short_query_max_words == 4
    assert s.rerank_top_k_pre == 25
    assert s.rerank_top_k_post == 10
    assert s.rerank_cache_max_entries == 64
    assert s.rerank_cache_ttl_seconds == 120.0


def test_tournament_p23_defaults_and_aliases(monkeypatch: pytest.MonkeyPatch):
    s = get_settings()
    assert s.tournament_enabled is True
    assert s.tournament_n == 3
    assert s.tournament_models == ("claude-sonnet-3.5,deepseek-chat,claude-haiku-3.5")
    assert s.tournament_temperatures == "0.3,0.7,1.0"
    assert s.tournament_max_cost_usd == 0.10
    assert s.tournament_max_replans == 2
    assert s.tournament_judge_model == "claude-sonnet-3.5"
    assert s.judge_mcp_enabled is False
    assert s.judge_mcp_url == "http://localhost:8766"

    monkeypatch.setenv("ORYA_TOURNAMENT_ENABLED", "false")
    monkeypatch.setenv("TOURNAMENT_N", "2")
    monkeypatch.setenv("ORYA_TOURNAMENT_MAX_COST_USD", "0.05")
    monkeypatch.setenv("ORYA_JUDGE_MCP_ENABLED", "true")
    clear_settings_cache()
    s = get_settings()
    assert s.tournament_enabled is False
    assert s.tournament_n == 2
    assert s.tournament_max_cost_usd == 0.05
    assert s.judge_mcp_enabled is True


def test_oriahs_search_p01_defaults_and_aliases(monkeypatch: pytest.MonkeyPatch):
    s = get_settings()
    assert s.oriahs_search_enabled is True
    assert s.oriahs_search_top_k_default == 20
    assert s.oriahs_search_top_k_max == 100
    assert s.oriahs_search_cache_ttl_s == 3600
    assert s.oriahs_search_rerank is True
    assert s.oriahs_search_fusion == "rrf"
    assert s.oriahs_search_explain is False

    monkeypatch.setenv("ORYA_ORIAHS_SEARCH_TOP_K_DEFAULT", "7")
    monkeypatch.setenv("ORIAHS_SEARCH_MAX_RESULTS", "60")
    monkeypatch.setenv("ORYA_ORIAHS_SEARCH_FUSION", "weighted")
    clear_settings_cache()
    s = get_settings()
    assert s.oriahs_search_top_k_default == 7
    assert s.oriahs_search_top_k_max == 60
    assert s.oriahs_search_fusion == "weighted"


def test_oriahs_index_p02_defaults_and_aliases(monkeypatch: pytest.MonkeyPatch):
    s = get_settings()
    assert s.oriahs_index_enabled is True
    assert s.oriahs_index_debounce_s == 5.0
    assert s.oriahs_index_cache_ttl_s == 3600

    monkeypatch.setenv("ORYA_ORIAHS_INDEX_ENABLED", "false")
    monkeypatch.setenv("ORYA_ORIAHS_INDEX_DEBOUNCE_S", "0")
    monkeypatch.setenv("ORIAHS_INDEX_CACHE_TTL", "120")
    clear_settings_cache()
    s = get_settings()
    assert s.oriahs_index_enabled is False
    assert s.oriahs_index_debounce_s == 0.0
    assert s.oriahs_index_cache_ttl_s == 120


def test_code_chunker_p03_defaults_and_aliases(monkeypatch: pytest.MonkeyPatch):
    s = get_settings()
    assert s.code_chunker_enabled is True
    assert s.code_chunker_cache_ttl_s == 3600

    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    monkeypatch.setenv("ORYA_CODE_CHUNKER_CACHE_TTL_S", "120")
    clear_settings_cache()
    s = get_settings()
    assert s.code_chunker_enabled is False
    assert s.code_chunker_cache_ttl_s == 120


def test_oriahs_p04_defaults_and_env_overrides(monkeypatch: pytest.MonkeyPatch):
    s = get_settings()
    assert s.oriahs_wait_index_enabled is True
    assert s.oriahs_wait_poll_interval_s == 0.5
    assert s.oriahs_wait_timeout_s == 60.0
    assert s.oriahs_delete_enabled is True
    assert s.oriahs_delete_on_rm_enabled is True
    assert s.oriahs_docid_cache_ttl_s == 3600

    monkeypatch.setenv("ORYA_ORIAHS_WAIT_INDEX_ENABLED", "false")
    monkeypatch.setenv("ORYA_ORIAHS_WAIT_POLL_INTERVAL_S", "0.2")
    monkeypatch.setenv("ORYA_ORIAHS_WAIT_TIMEOUT_S", "3")
    monkeypatch.setenv("ORYA_ORIAHS_DELETE_ENABLED", "false")
    monkeypatch.setenv("ORYA_ORIAHS_DELETE_ON_RM_ENABLED", "false")
    monkeypatch.setenv("ORYA_ORIAHS_DOCID_CACHE_TTL_S", "120")
    clear_settings_cache()
    s = get_settings()
    assert s.oriahs_wait_index_enabled is False
    assert s.oriahs_wait_poll_interval_s == 0.2
    assert s.oriahs_wait_timeout_s == 3.0
    assert s.oriahs_delete_enabled is False
    assert s.oriahs_delete_on_rm_enabled is False
    assert s.oriahs_docid_cache_ttl_s == 120


def test_predictive_planner_p22_defaults_and_env_overrides(
    monkeypatch: pytest.MonkeyPatch,
):
    s = get_settings()
    assert s.predictive_planner_enabled is False
    assert s.predictive_planner_model == "qwen-3b"
    assert s.predictive_planner_tick_s == 1.0
    assert s.predictive_confidence_threshold == 0.6
    assert s.predictive_heat_ttl_s == 300.0
    assert s.predictive_false_positive_penalty == 0.8
    assert s.predictive_dpo_interval == 100

    monkeypatch.setenv("PREDICTIVE_PLANNER_ENABLED", "true")
    monkeypatch.setenv("ORYA_PREDICTIVE_PLANNER_MODEL", "ollama-coder")
    monkeypatch.setenv("PREDICTIVE_PLANNER_TICK_S", "2.5")
    monkeypatch.setenv("PREDICTIVE_CONFIDENCE_THRESHOLD", "0.75")
    monkeypatch.setenv("PREDICTIVE_HEAT_TTL_S", "120")
    monkeypatch.setenv("PREDICTIVE_FALSE_POSITIVE_PENALTY", "0.5")
    monkeypatch.setenv("PREDICTIVE_DPO_INTERVAL", "10")
    clear_settings_cache()
    s = get_settings()
    assert s.predictive_planner_enabled is True
    assert s.predictive_planner_model == "ollama-coder"
    assert s.predictive_planner_tick_s == 2.5
    assert s.predictive_confidence_threshold == 0.75
    assert s.predictive_heat_ttl_s == 120.0
    assert s.predictive_false_positive_penalty == 0.5
    assert s.predictive_dpo_interval == 10


def test_get_settings_is_singleton():
    assert get_settings() is get_settings()


def test_module_level_settings_attribute():
    from app.core.config import settings  # noqa: PLC0415

    assert isinstance(settings, Settings)
    assert settings.llm_provider == "anthropic"


# --- env overrides -------------------------------------------------------


def test_env_overrides(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("ORYA_LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("DATABASE_URL", "postgresql://db:5432/x")
    monkeypatch.setenv("ORYA_PERMISSION_POLICY", "permissive")
    monkeypatch.setenv("ORYA_RECURSION_LIMIT", "50")
    monkeypatch.setenv("ORYA_AGENT_SOFT_STOP_ENABLED", "false")
    monkeypatch.setenv("ORYA_AGENT_FINALIZE_RESERVE", "7")
    monkeypatch.setenv("ORYA_DOOM_LOOP_THRESHOLD", "5")
    monkeypatch.setenv("ORYA_DOOM_LOOP_ACTION", "finalize")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    clear_settings_cache()
    s = get_settings()
    assert s.llm_provider == "deepseek"
    assert s.llm_model == "deepseek-chat"
    assert s.database_url == "postgresql://db:5432/x"
    assert s.permission_policy == "permissive"
    assert s.recursion_limit == 50
    assert s.agent_soft_stop_enabled is False
    assert s.agent_finalize_reserve == 7
    assert s.doom_loop_threshold == 5
    assert s.doom_loop_action == "finalize"
    assert s.log_level == "DEBUG"


def test_pkg_registry_env_overrides(monkeypatch: pytest.MonkeyPatch):
    """P-37: indexes/registries come from settings only (CSV or JSON)."""
    monkeypatch.setenv(
        "ORYA_PKG_PIP_INDEX_URLS",
        "https://pypi.org/simple,https://mirror.example/simple",
    )
    monkeypatch.setenv("ORYA_PKG_NPM_REGISTRIES", '["https://registry.npmjs.org/"]')
    clear_settings_cache()
    s = get_settings()
    assert s.pkg_pip_index_urls_list == [
        "https://pypi.org/simple",
        "https://mirror.example/simple",
    ]
    assert s.pkg_npm_registries_list == ["https://registry.npmjs.org/"]


def test_recovery_env_overrides(monkeypatch: pytest.MonkeyPatch):
    """M-28 budgets come from the env, like every other loop knob."""
    monkeypatch.setenv("ORYA_RECOVERY_MAX_ROUNDS", "1")
    monkeypatch.setenv("ORYA_RECOVERY_VARIANTS", "2")
    monkeypatch.setenv("ORYA_LLM_RETRY_ATTEMPTS", "5")
    monkeypatch.setenv("ORYA_LLM_RETRY_BACKOFF_SECONDS", "0.25")
    clear_settings_cache()

    s = get_settings()

    assert s.recovery_max_rounds == 1
    assert s.recovery_variants == 2
    assert s.llm_retry_attempts == 5
    assert s.llm_retry_backoff_seconds == 0.25


def test_dotenv_is_read(tmp_path: Path):
    (tmp_path / ".env").write_text(
        "ORYA_LLM_PROVIDER=qwen\nDATABASE_URL=postgresql://from-dotenv:5432/y\n",
        encoding="utf-8",
    )
    clear_settings_cache()
    s = get_settings()
    assert s.llm_provider == "qwen"
    assert s.database_url == "postgresql://from-dotenv:5432/y"


# --- ~/.orya/config.yaml fallback -----------------------------------------


def test_yaml_fallback_default_provider_and_model(tmp_path: Path):
    _write_config(
        {
            "llm": {
                "default_provider": "glm",
                "default_model": "glm-4.5",
            }
        },
        tmp_path,
    )
    clear_settings_cache()
    s = get_settings()
    assert s.llm_provider == "glm"
    assert s.llm_model == "glm-4.5"


def test_env_wins_over_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config({"llm": {"default_provider": "glm"}}, tmp_path)
    monkeypatch.setenv("ORYA_LLM_PROVIDER", "deepseek")
    clear_settings_cache()
    assert get_settings().llm_provider == "deepseek"


def test_yaml_top_level_fallbacks(tmp_path: Path):
    _write_config(
        {
            "permission_policy": "permissive",
            "log_level": "WARNING",
            "redis_url": "redis://yaml-host:6379/1",
            "recursion_limit": 40,
            "context_max_tokens": 64_000,
            "memory_dir": str(Path("~/.orya/custom-memory").expanduser()),
            "sessions_dir": str(Path("~/.orya/custom-sessions").expanduser()),
        },
        tmp_path,
    )
    clear_settings_cache()
    s = get_settings()
    assert s.permission_policy == "permissive"
    assert s.log_level == "WARNING"
    assert s.redis_url == "redis://yaml-host:6379/1"
    assert s.recursion_limit == 40
    assert s.context_max_tokens == 64_000
    assert s.memory_dir == Path.home() / ".orya" / "custom-memory"
    assert s.sessions_dir == Path.home() / ".orya" / "custom-sessions"


def test_yaml_fallback_applies_when_no_yaml(tmp_path: Path):
    # No config.yaml at all -> defaults still work
    clear_settings_cache()
    assert get_settings().llm_provider == "anthropic"
    assert not (tmp_path / "config.yaml").exists()


# --- ${ENV_VAR} expansion -------------------------------------------------


def test_env_var_expansion(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TEST_API_KEY_XYZ", "sk-expanded")
    cfg = load_expanded_user_config()
    assert cfg == {}  # no config file -> {}
    _write_config(
        {"llm": {"providers": {"deepseek": {"api_key": "${TEST_API_KEY_XYZ}"}}}},
        Path(os.environ["ORYA_CONFIG_PATH"]).parent,
    )
    block = provider_block("deepseek")
    assert block["api_key"] == "sk-expanded"
    assert not is_unresolved(block["api_key"])


def test_unresolved_placeholder_detected(monkeypatch: pytest.MonkeyPatch):
    _write_config(
        {"llm": {"providers": {"deepseek": {"api_key": "${MISSING_VAR_123}"}}}},
        Path(os.environ["ORYA_CONFIG_PATH"]).parent,
    )
    block = provider_block("deepseek")
    assert block["api_key"] == "${MISSING_VAR_123}"
    assert is_unresolved(block["api_key"])
    assert is_unresolved(None)
    assert is_unresolved("")


# --- validation ----------------------------------------------------------


def test_permission_policy_literal_validation():
    with pytest.raises(ValidationError):
        Settings(permission_policy="banana")


def test_secretstr_never_leaked(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_LLM_API_KEY", "sk-super-secret-42")
    clear_settings_cache()
    s = get_settings()
    assert isinstance(s.llm_api_key, SecretStr)
    assert "sk-super-secret-42" not in repr(s)
    assert "sk-super-secret-42" not in str(s)
    assert s.llm_api_key.get_secret_value() == "sk-super-secret-42"


def test_memory_dir_tilde_expansion(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_MEMORY_DIR", "~/memory-override")
    clear_settings_cache()
    assert get_settings().memory_dir == Path.home() / "memory-override"


def test_sessions_dir_tilde_expansion(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_SESSIONS_DIR", "~/sessions-override")
    clear_settings_cache()
    assert get_settings().sessions_dir == Path.home() / "sessions-override"


# --- helpers / shim -------------------------------------------------------


def test_user_config_path_override(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_CONFIG_PATH", "/tmp/custom/orya.yaml")
    assert user_config_path() == Path("/tmp/custom/orya.yaml")
    monkeypatch.delenv("ORYA_CONFIG_PATH")
    assert user_config_path() == Path.home() / ".orya" / "config.yaml"


def test_llm_block_and_provider_block_helpers(tmp_path: Path):
    _write_config({"llm": {"default_provider": "ollama", "providers": {}}}, tmp_path)
    block = llm_block()
    assert block["default_provider"] == "ollama"
    assert provider_block("nope") == {}
    assert llm_block({"llm": "not-a-dict"}) == {}


def test_settings_shim_reexports():
    from app.core.llm import settings as shim

    assert shim.get_settings is get_settings
    assert shim.user_config_path is user_config_path
    assert shim.is_unresolved is is_unresolved
    assert shim.llm_block is llm_block
    assert shim.provider_block is provider_block


def test_clear_settings_cache_resets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_LLM_PROVIDER", "groq")
    clear_settings_cache()
    assert get_settings().llm_provider == "groq"
    monkeypatch.delenv("ORYA_LLM_PROVIDER")
    assert get_settings().llm_provider == "groq"  # still cached
    clear_settings_cache()
    assert get_settings().llm_provider == "anthropic"


def test_factory_seam_still_works_with_merged_settings(tmp_path: Path):
    """M-01 factory must honour config.yaml defaults merged by get_settings()."""
    from app.core.llm import get_llm

    _write_config(
        {"llm": {"default_provider": "ollama", "default_model": "qwen2.5-coder:14b"}},
        tmp_path,
    )
    clear_settings_cache()
    llm = get_llm()
    assert llm.openai_api_base == "http://localhost:11434/v1"
    assert llm.model == "qwen2.5-coder:14b"


# --- deployment profile / prod-guard (A-12) --------------------------------


def test_app_env_defaults_to_dev():
    assert get_settings().app_env == "dev"


def test_prod_guard_aggregates_all_violations(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_ENV", "prod")
    clear_settings_cache()
    with pytest.raises(ValidationError) as excinfo:
        get_settings()
    message = str(excinfo.value)
    assert "AUTH_ENABLED=true" in message
    assert "ORYA_RATE_LIMIT_ENABLED=true" in message
    assert "CORS_ORIGINS=" in message


def test_prod_guard_passes_with_safe_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_ENV", "prod")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET_KEY", "s" * 32)
    monkeypatch.setenv("ORYA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:8001")
    clear_settings_cache()
    assert get_settings().app_env == "prod"


def test_prod_guard_rejects_wildcard_cors(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_ENV", "prod")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET_KEY", "s" * 32)
    monkeypatch.setenv("ORYA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("CORS_ORIGINS", "*")
    clear_settings_cache()
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        get_settings()


def test_prod_guard_requires_auth_secret(monkeypatch: pytest.MonkeyPatch):
    """auth_enabled without a secret still fails the A-00 validator first."""
    monkeypatch.setenv("ORYA_ENV", "prod")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("ORYA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:8001")
    clear_settings_cache()
    with pytest.raises(ValidationError, match="AUTH_SECRET_KEY"):
        get_settings()


def test_prod_warnings_empty_in_dev():
    assert get_settings().prod_warnings() == []


def test_prod_warnings_report_encryption_and_localhost(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ORYA_ENV", "prod")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET_KEY", "s" * 32)
    monkeypatch.setenv("ORYA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:8001")
    clear_settings_cache()
    warnings = get_settings().prod_warnings()
    assert any("SESSION_LOG_ENCRYPTION" in w for w in warnings)
    assert any("DATABASE_URL" in w for w in warnings)
    assert any("REDIS_URL" in w for w in warnings)


def test_log_level_normalized_to_uppercase(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOG_LEVEL", "debug")
    clear_settings_cache()
    assert get_settings().log_level == "DEBUG"


def test_log_level_invalid_rejected():
    with pytest.raises(ValidationError, match="LOG_LEVEL"):
        Settings(log_level="VERBOSE")


def test_sampler_proxy_url_env_alias(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_SAMPLER_PROXY_URL", "http://custom-proxy:9999")
    clear_settings_cache()
    assert get_settings().sampler_proxy_url == "http://custom-proxy:9999"


def test_langfuse_export_env_aliases(monkeypatch: pytest.MonkeyPatch):
    """A-15: LANGFUSE_* env vars map to the export settings (auto-on)."""
    monkeypatch.setenv("LANGFUSE_HOST", "http://langfuse.local:3000")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_DIRECT_URL", "http://langfuse-direct:3000")
    clear_settings_cache()
    s = get_settings()
    assert s.langfuse_host == "http://langfuse.local:3000"
    assert s.langfuse_public_key is not None
    assert s.langfuse_public_key.get_secret_value() == "pk-test"
    assert s.langfuse_secret_key is not None
    assert s.langfuse_secret_key.get_secret_value() == "sk-test"
    assert s.langfuse_direct_url == "http://langfuse-direct:3000"
    assert s.langfuse_export_enabled is True


def test_langfuse_export_defaults(monkeypatch: pytest.MonkeyPatch):
    """A-15: no LANGFUSE_* configured; kill-switch defaults to true."""
    s = get_settings()
    assert s.langfuse_host is None
    assert s.langfuse_public_key is None
    assert s.langfuse_secret_key is None
    assert s.langfuse_direct_url is None
    assert s.langfuse_export_enabled is True

    monkeypatch.setenv("ORYA_LANGFUSE_EXPORT_ENABLED", "false")
    clear_settings_cache()
    assert get_settings().langfuse_export_enabled is False


def test_agents_md_defaults():
    s = get_settings()
    assert s.agents_md_enabled is True
    assert s.agents_md_global_dir == Path.home() / ".orya" / "agents"
    assert s.agents_md_filenames == ["AGENTS.md", "AGENT.md", "CLAUDE.md"]
    assert s.agents_md_instruction_globs == []
    assert s.agents_md_max_file_bytes == 262_144
    assert s.agents_md_max_total_bytes == 1_048_576
    assert s.agents_md_reference_max_depth == 5
    assert s.agents_md_shell_timeout_s == 5.0
    assert s.agents_md_shell_output_max_bytes == 4_096


def test_agents_md_env_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("ORYA_AGENTS_MD_ENABLED", "false")
    monkeypatch.setenv("ORYA_AGENTS_MD_GLOBAL_DIR", "~/custom-agents")
    monkeypatch.setenv("ORYA_AGENTS_MD_FILENAMES", "AGENTS.md,TEAM.md")
    monkeypatch.setenv("ORYA_AGENTS_MD_MAX_FILE_BYTES", "1024")
    monkeypatch.setenv("ORYA_AGENTS_MD_REFERENCE_MAX_DEPTH", "2")
    clear_settings_cache()

    s = get_settings()
    assert s.agents_md_enabled is False
    assert s.agents_md_global_dir == Path.home() / "custom-agents"
    assert s.agents_md_filenames == ["AGENTS.md", "TEAM.md"]
    assert s.agents_md_max_file_bytes == 1024
    assert s.agents_md_reference_max_depth == 2


def test_agents_md_yaml_fallback(tmp_path: Path):
    _write_config(
        {
            "agents_md": {
                "enabled": False,
                "max_total_bytes": 2048,
                "instruction_globs": ["docs/**/*.md"],
            }
        },
        tmp_path,
    )
    clear_settings_cache()

    s = get_settings()
    assert s.agents_md_enabled is False
    assert s.agents_md_max_total_bytes == 2048
    assert s.agents_md_instruction_globs == ["docs/**/*.md"]
