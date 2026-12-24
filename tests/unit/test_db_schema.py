"""Unit tests for M-03 — app/db/schema.sql and migration files."""

from __future__ import annotations

import re
from pathlib import Path

from app.db.migrate import MIGRATIONS_DIR, load_migrations

SCHEMA_PATH = Path(__file__).parents[2] / "app" / "db" / "schema.sql"

REQUIRED_TABLES = (
    "sessions",
    "messages",
    "tool_calls",
    "memory_audit_log",
    "experiments",
    "experiment_events",
    "llm_migrations",
    "llm_migration_snapshots",
)


def _schema_sql() -> str:
    return SCHEMA_PATH.read_text(encoding="utf-8").lower()


def test_schema_declares_all_required_tables():
    sql = _schema_sql()
    for table in REQUIRED_TABLES:
        assert f"create table if not exists {table}" in sql, f"missing table {table}"


def test_schema_messages_references_sessions():
    sql = _schema_sql()
    assert "references sessions (session_id) on delete cascade" in sql


def test_schema_tool_calls_references_sessions_and_messages():
    sql = _schema_sql()
    assert "references sessions (session_id) on delete cascade" in sql
    assert "references messages (id) on delete set null" in sql


def test_schema_messages_seq_unique_per_session():
    sql = _schema_sql()
    assert "unique (session_id, seq)" in sql


def test_schema_has_expected_indexes():
    sql = _schema_sql()
    for index in (
        "idx_messages_session_id",
        "idx_tool_calls_session_id",
        "idx_memory_audit_log_ts",
    ):
        assert index in sql, f"missing index {index}"


def test_schema_status_and_outcome_check_constraints():
    sql = _schema_sql()
    assert "('active', 'closed', 'aborted')" in sql
    assert "('success', 'error', 'denied', 'aborted', 'timeout')" in sql


def test_migrations_dir_has_initial_migration():
    assert (MIGRATIONS_DIR / "0001_init.sql").exists()


def test_migration_file_names_follow_convention():
    for path in MIGRATIONS_DIR.glob("*.sql"):
        assert re.fullmatch(r"\d{4}_[a-z0-9_]+", path.stem), (
            f"migration {path.name} must match NNNN_name.sql"
        )


def test_load_migrations_sorted_unique_versions():
    migrations = load_migrations()
    versions = [version for version, _ in migrations]
    assert versions == sorted(versions)
    assert len(versions) == len(set(versions))
    assert "0001_init" in versions


def test_every_schema_table_appears_in_migrations():
    """schema.sql (canonical) must not drift from applied migrations."""
    combined = "\n".join(sql for _, sql in load_migrations()).lower()
    for table in REQUIRED_TABLES:
        assert f"create table if not exists {table}" in combined


def test_pgcrypto_declared_in_schema_and_migrations():
    """A-05: pgcrypto extension must be enabled in both schema.sql and a migration."""
    assert "create extension if not exists pgcrypto" in _schema_sql()
    combined = "\n".join(sql for _, sql in load_migrations()).lower()
    assert "create extension if not exists pgcrypto" in combined


TENANT_TABLES = (
    "sessions",
    "messages",
    "tool_calls",
    "memory_audit_log",
    "session_branches",
    "branch_turns",
    "merge_history",
    "experiments",
    "experiment_events",
    "llm_migrations",
    "llm_migration_snapshots",
)


def test_p07_schema_has_experiment_assignment_columns():
    sql = _schema_sql()
    assert "experiment_id" in sql
    assert "experiment_variant" in sql
    combined = _migration_sql()
    assert "alter table sessions add column if not exists experiment_id" in combined
    assert (
        "alter table sessions add column if not exists experiment_variant" in combined
    )


def test_p10_schema_has_migration_tables_and_snapshot_columns():
    sql = _schema_sql()
    for column in ("old_model", "new_model", "phase_pct", "sticky_salt", "in_canary"):
        assert column in sql, column
    assert "create table if not exists llm_migrations" in sql
    assert "create table if not exists llm_migration_snapshots" in sql
    combined = _migration_sql()
    assert "create table if not exists llm_migrations" in combined
    assert "create table if not exists llm_migration_snapshots" in combined


def test_p41_schema_and_migration_declare_agent_mode():
    """P-41: persistent sessions.agent_mode with CHECK + DEFAULT in both places."""
    sql = _schema_sql()
    assert re.search(r"agent_mode\s+text\s+not\s+null\s+default\s+'build'", sql)
    assert "check (agent_mode in ('architect', 'plan', 'build'))" in sql
    migration = (
        (MIGRATIONS_DIR / "0007_agent_modes.sql").read_text(encoding="utf-8").lower()
    )
    assert (
        "alter table sessions add column if not exists agent_mode text not null "
        "default 'build'" in migration
    )
    assert "pg_constraint" in migration
    assert "sessions_agent_mode_check" in migration
    assert "check (agent_mode in ('architect', 'plan', 'build'))" in migration


def _migration_sql() -> str:
    return "\n".join(sql for _, sql in load_migrations()).lower()


def test_every_app_table_has_tenant_rls_policy():
    """P-06: no app table may be left outside tenant isolation."""
    for sql in (_schema_sql(), _migration_sql()):
        for table in TENANT_TABLES:
            assert f"alter table {table} enable row level security" in sql, table
            assert f"alter table {table} force row level security" in sql, table
            assert f"create policy tenant_isolation_{table} on {table}" in sql, table
        assert "current_setting('app.current_tenant', true)" in sql


def test_every_app_table_has_tenant_id_column():
    for sql in (_schema_sql(), _migration_sql()):
        for table in TENANT_TABLES:
            assert "tenant_id" in sql, table
    # P-07 tables are created with tenant_id inline; P-06 tables gained it via
    # an ALTER in the 0004 migration.
    for table in TENANT_TABLES[:7]:
        assert (
            f"alter table {table} add column if not exists tenant_id"
            in _migration_sql()
        ), table
    for table in TENANT_TABLES[7:]:
        assert f"create table if not exists {table}" in _migration_sql(), table
