"""0005_ab_framework: sticky A/B experiments and per-turn events (P-07, A-11).

Adds the session assignment columns plus two tenant-isolated tables:
``experiments`` (variant/sequential config from the admin UI) and
``experiment_events`` (one scored row per turn, aggregated into daily
per-variant metrics). Downgrade drops the policies, tables and columns.
"""

from __future__ import annotations

from alembic import op

# revision identifiers, used by Alembic.
revision = "0005_ab_framework"
down_revision = "0004_multi_tenant_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.db.migrate import MIGRATIONS_DIR

    op.execute((MIGRATIONS_DIR / "0005_ab_framework.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    for table in ("experiment_events", "experiments"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP INDEX IF EXISTS idx_experiment_events_session")
    op.execute("DROP INDEX IF EXISTS idx_experiment_events_day")
    op.execute("DROP TABLE IF EXISTS experiment_events")
    op.execute("DROP TABLE IF EXISTS experiments")
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS experiment_variant")
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS experiment_id")
