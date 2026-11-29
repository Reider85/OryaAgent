"""0004_multi_tenant_rls: tenant_id and row-level security (P-06, A-11).

All seven app tables gain a tenant_id column and a fail-closed policy keyed on
``app.current_tenant``. FORCE is required because the app connects as the table
owner. LangGraph checkpoint tables are intentionally out of scope (library
owned, separate psycopg pool). Downgrade drops the policies, RLS flags and
columns in reverse order.
"""

from __future__ import annotations

from alembic import op

# revision identifiers, used by Alembic.
revision = "0004_multi_tenant_rls"
down_revision = "0003_branch_schema"
branch_labels = None
depends_on = None

_TABLES = (
    "merge_history",
    "branch_turns",
    "session_branches",
    "memory_audit_log",
    "tool_calls",
    "messages",
    "sessions",
)


def upgrade() -> None:
    from app.db.migrate import MIGRATIONS_DIR

    op.execute(
        (MIGRATIONS_DIR / "0004_multi_tenant_rls.sql").read_text(encoding="utf-8")
    )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS tenant_id")
    for index in (
        "idx_sessions_tenant_id",
        "idx_messages_tenant_id",
        "idx_tool_calls_tenant_id",
    ):
        op.execute(f"DROP INDEX IF EXISTS {index}")
