"""0007_agent_modes: persistent agent mode on sessions (P-41, A-11).

Adds ``sessions.agent_mode TEXT NOT NULL DEFAULT 'build'`` with a CHECK
constraint for ``('architect', 'plan', 'build')``; existing rows receive
``'build'`` from the column default. The SQL file is idempotent (``IF NOT
EXISTS`` + a ``pg_constraint`` guard in a ``DO $$`` block).

Downgrade (``alembic downgrade 0006_llm_migration_framework`` or manual
removal) drops the constraint and then the column, reversing the upgrade.
"""

from __future__ import annotations

from alembic import op

# revision identifiers, used by Alembic.
revision = "0007_agent_modes"
down_revision = "0006_llm_migration_framework"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.db.migrate import MIGRATIONS_DIR

    op.execute((MIGRATIONS_DIR / "0007_agent_modes.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        "ALTER TABLE sessions DROP CONSTRAINT IF EXISTS sessions_agent_mode_check"
    )
    op.execute("ALTER TABLE sessions DROP COLUMN IF EXISTS agent_mode")
