"""0006_llm_migration_framework: canary rollouts and session snapshots (P-10, A-11).

Adds the tenant-isolated ``llm_migrations`` (definition, ramp phase, status)
and ``llm_migration_snapshots`` (pre-switch model/provider per session) tables.
Downgrade drops the policies, index and tables in reverse order.
"""

from __future__ import annotations

from alembic import op

# revision identifiers, used by Alembic.
revision = "0006_llm_migration_framework"
down_revision = "0005_ab_framework"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.db.migrate import MIGRATIONS_DIR

    op.execute(
        (MIGRATIONS_DIR / "0006_llm_migration_framework.sql").read_text(
            encoding="utf-8"
        )
    )


def downgrade() -> None:
    for table in ("llm_migration_snapshots", "llm_migrations"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP INDEX IF EXISTS idx_llm_migration_snapshots_lookup")
    op.execute("DROP TABLE IF EXISTS llm_migration_snapshots")
    op.execute("DROP TABLE IF EXISTS llm_migrations")
