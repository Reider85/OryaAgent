"""
OryaAgent v7.0 — FastAPI entry point.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.api.batch import router as batch_router
from app.api.experiments import router as experiments_router
from app.api.github_actions import router as github_actions_router
from app.api.health import router as health_router
from app.api.learn import router as learn_router
from app.api.llm import openai_compat_router
from app.api.llm import router as llm_router
from app.api.llm_migration import router as llm_migration_router
from app.api.memory import router as memory_router
from app.api.metrics import router as metrics_router
from app.api.middleware import install_middleware
from app.api.sessions import router as sessions_router
from app.api.skills import router as skills_router
from app.api.slash import router as slash_router
from app.api.sqlite_store import router as sqlite_store_router
from app.api.workspace import router as workspace_router
from app.core.logging_setup import (
    configure_cli_logging,
    install_file_logger,
    route_uvicorn_logs_to_root,
)

# Import UI routers
from app.ui.branch_manager_ui import router as branch_manager_ui_router
from app.ui.hooks_ui import router as hooks_ui_router
from app.ui.skills_ui import router as skills_ui_router
from app.web.memory_ui import router as memory_ui_router
from app.web.web_sessions import router as web_sessions_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger(__name__)


def _configured_level() -> int:
    """Numeric log level from ``settings.log_level`` (``LOG_LEVEL``)."""
    from app.core.config import get_settings

    name = str(get_settings().log_level or "INFO").upper()
    return getattr(logging, name, logging.INFO)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Wire the M-21 cache backend, the M-14 projection worker and M-27 compaction.

    ``init_cache`` probes Redis per ``settings.cache_backend`` (``auto``
    falls back to the in-memory backend with a warning) and
    ``close_cache`` releases the client on shutdown. The worker
    soft-fails without PostgreSQL (logged warning, retried on the next
    pass) so ``/health`` and unit tests keep working with no database
    running. The compaction worker sleeps
    ``settings.memory_compact_interval_s`` between passes (0 disables it)
    and never lets a failed pass kill the loop.

    File logging is installed here, not at import time: uvicorn applies
    its own ``dictConfig`` after importing the app, so only a post-startup
    hook can route the ``uvicorn*`` loggers (and their ASGI tracebacks)
    into ``logs/api.log``.

    ``init_rate_limiter`` (A-01) probes Redis only while
    ``ORYA_RATE_LIMIT_ENABLED`` is on — the default off kill-switch keeps
    startup zero-cost. ``init_cost_store`` (A-13) follows the same
    contract behind ``ORYA_COST_ROUTER_ENABLED``. ``init_exporter``
    (A-15) starts the Langfuse OTLP worker only when ``LANGFUSE_HOST``
    and both keys are configured (auto-on; ``ORYA_LANGFUSE_EXPORT_ENABLED=false``
    forces it off); shutdown flushes the queue best-effort.
    ``init_observability_sdk`` (A-16) probes the agent_obs seam and
    logs availability — no workers, nothing to shut down.
    ``pool_health_worker`` (A-20) probes the pooled LLM connections every
    ``LLM_POOL_HEALTH_INTERVAL`` seconds (0 disables it; tests pin 0) and
    shutdown closes every pooled client. P-00 applies the effective MCP
    client config once at startup, runs a best-effort OriaHS readiness probe
    (a degraded backend only logs a warning) and closes both the facade and
    backend clients on shutdown. P-28 additionally opens the configured
    external MCP sessions (``~/.orya/mcp.json`` / ``ORYA_MCP_SERVERS``),
    warms the ``mcp__*`` tool bridge once and degrades an unreachable server
    to a warning — the UI never sees that error. P-22 starts the predictive
    planner tick loop only when ``PREDICTIVE_PLANNER_ENABLED`` is on; every
    tick error is logged and counted, and shutdown always cancels the task.
    """
    from app.core.auth.rate_limit import close_rate_limiter, init_rate_limiter
    from app.core.cache import close_cache, init_cache
    from app.core.chaos import activate_from_settings
    from app.core.config import get_settings
    from app.core.cost_tracker import (
        close_cost_store,
        init_cost_store,
        integrate_github_actions_monitoring,
    )
    from app.core.github_actions import (
        close_github_actions_monitor,
        init_github_actions_monitor,
    )
    from app.core.hybrid_runner_router import (
        close_hybrid_runner_router,
        init_hybrid_runner_router,
    )
    from app.core.llm.connection_pool import (
        get_connection_pool,
        pool_health_worker,
    )
    from app.core.local_runner_health import (
        close_local_runner_health,
        init_local_runner_health,
    )
    from app.core.mcp_config import get_mcp_config
    from app.core.memory.compactor import compaction_worker
    from app.core.memory.outbox import start_drain_worker, stop_drain_worker
    from app.core.observability.langfuse import init_exporter, shutdown_exporter
    from app.core.observability.sdk import init_observability_sdk
    from app.core.oriahs_client import close_oriahs_client, get_oriahs_client
    from app.core.workflow.predictive_planner import (
        start_predictive_planner,
        stop_predictive_planner,
    )
    from app.db.session_log import projection_worker
    from app.mcp.bridge import build_mcp_tools, reset_mcp_tools, set_mcp_tools
    from app.mcp.client import close_mcp_client, set_mcp_config
    from app.mcp.mcp_client_v2 import (
        get_mcp_client_factory,
        reset_mcp_client_factory,
    )
    from app.mcp.registry import reset_mcp_registry

    install_file_logger("api.log", level=_configured_level())
    route_uvicorn_logs_to_root()

    activate_from_settings()
    await init_cache()
    await init_rate_limiter()
    await init_cost_store()
    await close_mcp_client()
    set_mcp_config(get_mcp_config())
    if get_settings().mcp_client_v2_enabled:
        reset_mcp_registry()
        reset_mcp_client_factory()
        mcp_factory = get_mcp_client_factory()
        await mcp_factory.open_all()
        set_mcp_tools(await build_mcp_tools(mcp_factory))
    if get_settings().oriahs_enabled:
        oriahs_health = await get_oriahs_client().health()
        if not oriahs_health.ok:
            logger.warning("OriaHS bootstrap probe degraded: %s", oriahs_health.error)
    init_exporter()
    init_observability_sdk()
    init_github_actions_monitor()
    init_hybrid_runner_router()
    init_local_runner_health()
    await integrate_github_actions_monitoring()
    projection_interval = get_settings().session_log_projection_interval_s
    task: asyncio.Task | None = None
    if projection_interval > 0:
        task = asyncio.create_task(projection_worker(interval_s=projection_interval))
    interval = get_settings().memory_compact_interval_s
    compact_task: asyncio.Task | None = None
    if interval > 0:
        compact_task = asyncio.create_task(compaction_worker(interval))
    settings = get_settings()
    l2_drain_task: asyncio.Task | None = None
    if settings.memory_l2_index_enabled and settings.oriahs_enabled:
        l2_drain_task = await start_drain_worker(settings.memory_l2_drain_interval_s)
    pool = get_connection_pool()
    pool_interval = get_settings().llm_pool_health_interval
    pool_task: asyncio.Task | None = None
    if pool.enabled and pool_interval > 0:
        pool_task = asyncio.create_task(pool_health_worker(pool_interval))
    if get_settings().predictive_planner_enabled:
        from app.core.dfc.dfc import initialize_dfc

        initialize_dfc()
        start_predictive_planner()
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if compact_task is not None:
            compact_task.cancel()
            with suppress(asyncio.CancelledError):
                await compact_task
        if l2_drain_task is not None:
            await stop_drain_worker()
        if pool_task is not None:
            pool_task.cancel()
            with suppress(asyncio.CancelledError):
                await pool_task
            await pool.aclose()
        await stop_predictive_planner()
        await close_rate_limiter()
        await close_cost_store()
        await close_github_actions_monitor()
        await close_hybrid_runner_router()
        await close_local_runner_health()
        await close_oriahs_client()
        await get_mcp_client_factory().close_all()
        reset_mcp_tools()
        reset_mcp_client_factory()
        reset_mcp_registry()
        await close_mcp_client()
        from app.batch.jobs import get_batch_jobs

        await get_batch_jobs().shutdown()
        await asyncio.to_thread(shutdown_exporter)
        await close_cache()


app = FastAPI(
    title="OryaAgent",
    description="Senior Python coding agent with UI and long-term memory",
    version="7.0.0",
    lifespan=_lifespan,
)

# A-00/A-01: Bearer-JWT auth, rate-limit, CORS, X-Request-ID (outermost last).
install_middleware(app)

app.include_router(github_actions_router)
app.include_router(llm_router)
app.include_router(openai_compat_router)
app.include_router(experiments_router)
app.include_router(llm_migration_router)
app.include_router(sessions_router)
app.include_router(slash_router)
app.include_router(learn_router)
app.include_router(memory_router)
app.include_router(metrics_router)
app.include_router(skills_router)
app.include_router(workspace_router)
app.include_router(health_router)
app.include_router(sqlite_store_router)
app.include_router(web_sessions_router)
app.include_router(batch_router)

# UI routers
app.include_router(branch_manager_ui_router)
app.include_router(hooks_ui_router)
app.include_router(skills_ui_router)
app.include_router(memory_ui_router)

# Next.js Web UI (B-11)
try:
    from app.web.nextjs_ui import router as nextjs_ui_router

    app.include_router(nextjs_ui_router, prefix="/web")
    logger.info("Next.js Web UI (B-11) enabled at /web/*")
except ImportError as e:
    logger.warning(f"Next.js Web UI (B-11) not available: {e}")


def main() -> None:
    """Console entry point (``orya``)."""
    import argparse

    parser = argparse.ArgumentParser(prog="orya", description="OryaAgent CLI")
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Run bash commands inside the OS sandbox (P-08); sets ORYA_SANDBOX_ENABLED=1",
    )
    sub = parser.add_subparsers(dest="command")

    import_parser = sub.add_parser(
        "import", help="Import provider config from another agent"
    )
    import_parser.add_argument(
        "--from",
        dest="source",
        required=True,
        choices=["opencode", "continue", "aider", "cline"],
        help="Source agent to import from",
    )

    db_parser = sub.add_parser("db", help="Database commands")
    db_sub = db_parser.add_subparsers(dest="db_command")
    db_sub.add_parser(
        "migrate", help="Apply pending migrations (A-11: alembic upgrade head)"
    )
    db_down_parser = db_sub.add_parser(
        "downgrade", help="Downgrade to a revision (e.g. base) — A-11"
    )
    db_down_parser.add_argument(
        "revision",
        help="Target revision id, e.g. base or 0002_session_log_encryption",
    )
    db_sub.add_parser("current", help="Print the current database revision (A-11)")

    config_parser = sub.add_parser("config", help="Configuration management")
    config_sub = config_parser.add_subparsers(dest="config_command")
    config_sub.add_parser("show", help="Print the effective settings (A-12)")
    config_check = config_sub.add_parser("check", help="Production-readiness check")
    config_check.add_argument(
        "--fix",
        action="store_true",
        help="Auto-fix obvious problems (auth secret, permissions.yml)",
    )

    auth_parser = sub.add_parser("auth", help="Auth commands (A-08)")
    auth_sub = auth_parser.add_subparsers(dest="auth_command")
    auth_token = auth_sub.add_parser(
        "token", help="Mint a JWT for a user (prints the token)"
    )
    auth_token.add_argument(
        "--user", default="dev", help="Subject id to encode as the JWT sub claim"
    )
    auth_token.add_argument(
        "--ttl", type=int, default=None, help="Lifetime in seconds (default: settings)"
    )

    from app.cli.acp import add_acp_parser
    from app.core.backup_cli import add_backup_parser
    from app.core.batch_cli import add_batch_parser

    add_backup_parser(sub)
    add_batch_parser(sub)
    add_acp_parser(sub)

    args = parser.parse_args()
    if args.sandbox:
        os.environ["ORYA_SANDBOX_ENABLED"] = "1"
    if not args.command:
        parser.print_help()
        return

    # P-30: ACP owns stdout for protocol frames; keep span debug logs off it.
    if args.command == "acp":
        os.environ.setdefault("ORYA_LLM_TRACE_EXPORTER", "off")

    # A-12: config diagnostics run before logging setup so a prod-guard
    # violation is reported as a readable message, not a traceback.
    if args.command == "config":
        from app.core.config_cli import run_config_check, run_config_show

        if args.config_command == "show":
            raise SystemExit(run_config_show())
        if args.config_command == "check":
            raise SystemExit(run_config_check())
        config_parser.print_help()
        raise SystemExit(0)

    from pydantic import ValidationError

    try:
        configure_cli_logging()
    except ValidationError as exc:  # prod-guard / fail-fast misconfiguration
        raise SystemExit(f"Configuration error: {exc}") from exc

    if args.command == "import":
        from app.core.llm.importers import IMPORTERS

        report = IMPORTERS[args.source]()
        lines = [
            f"Imported from {report.source} ({report.source_path})",
            f"  Config written:  {report.config_path}",
            f"  Providers found: {', '.join(report.found_providers) or '(none)'}",
        ]
        if report.default_provider:
            lines.append(
                f"  Default:         {report.default_provider}/{report.default_model or '?'}"
            )
        for note in report.notes:
            lines.append(f"  Note: {note}")
        logger.info("\n".join(lines))
        if report.missing_env_vars:
            logger.warning(
                "Set these env vars to activate providers: %s",
                "; ".join(f"{var}=..." for var in report.missing_env_vars),
            )
    elif args.command == "db" and args.db_command in {
        "migrate",
        "downgrade",
        "current",
    }:
        from app.db.migrate import apply_migrations, current_revision, downgrade

        async def _run_db_command() -> str:
            if args.db_command == "migrate":
                applied = await apply_migrations()
                if applied:
                    return "Applied migrations: " + ", ".join(applied)
                return "No pending migrations."
            if args.db_command == "downgrade":
                reverted = await downgrade(args.revision)
                if reverted:
                    return "Downgraded from: " + ", ".join(reverted)
                return f"Already at revision {args.revision}."
            revision = await current_revision()
            return f"Current revision: {revision or '(none — database not migrated)'}"

        message = asyncio.run(_run_db_command())
        logger.info(message)
        print(message)
    elif args.command == "backup":
        from app.core.backup_cli import run_backup_command

        raise SystemExit(run_backup_command(args))
    elif args.command == "batch":
        from app.core.batch_cli import run_batch_command

        raise SystemExit(run_batch_command(args))
    elif args.command == "acp":
        from app.cli.acp import run_acp_command

        raise SystemExit(run_acp_command(args))
    elif args.command == "auth" and args.auth_command == "token":
        from app.core.auth import AuthError, create_token

        try:
            token = create_token(args.user, ttl_s=args.ttl)
        except AuthError as exc:
            logger.error("Cannot mint token: %s", exc)
            raise SystemExit(1) from exc
        print(token)  # stdout carries the artifact (logs carry diagnostics)
    else:
        parser.print_help()
