-- P-41 agent modes: persistent mode on sessions. Idempotent; read by the
-- matching Alembic wrapper (alembic/versions/0007_agent_modes.py).
-- ADD COLUMN ... NOT NULL DEFAULT 'build' backfills existing rows with 'build'.
-- Manual removal / alembic downgrade 0006_llm_migration_framework:
--   ALTER TABLE sessions DROP CONSTRAINT IF EXISTS sessions_agent_mode_check;
--   ALTER TABLE sessions DROP COLUMN IF EXISTS agent_mode;

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS agent_mode TEXT NOT NULL DEFAULT 'build';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sessions_agent_mode_check'
          AND conrelid = 'sessions'::regclass
    ) THEN
        ALTER TABLE sessions
            ADD CONSTRAINT sessions_agent_mode_check
            CHECK (agent_mode IN ('architect', 'plan', 'build'));
    END IF;
END $$;
