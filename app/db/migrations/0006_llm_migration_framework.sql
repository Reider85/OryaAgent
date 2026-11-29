-- P-10 LLM-migration framework: rollout definitions and pre-switch session
-- snapshots. Idempotent; read by the corresponding Alembic wrapper.

CREATE TABLE IF NOT EXISTS llm_migrations (
    migration_id TEXT PRIMARY KEY,
    old_model    TEXT NOT NULL,
    new_model    TEXT NOT NULL,
    old_provider TEXT,
    new_provider TEXT,
    status       TEXT NOT NULL DEFAULT 'prepared'
                 CHECK (status IN ('prepared', 'active', 'rolled_back', 'completed')),
    phase_pct    INTEGER NOT NULL DEFAULT 0
                 CHECK (phase_pct IN (0, 1, 5, 25, 50, 100)),
    sticky_salt  TEXT NOT NULL DEFAULT '',
    config       JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    rolled_back_at TIMESTAMPTZ,
    tenant_id    UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    )
);

CREATE TABLE IF NOT EXISTS llm_migration_snapshots (
    id            BIGSERIAL PRIMARY KEY,
    migration_id  TEXT NOT NULL,
    session_id    TEXT NOT NULL REFERENCES sessions (session_id) ON DELETE CASCADE,
    old_model     TEXT NOT NULL,
    old_provider  TEXT,
    prompt_version TEXT,
    assignment    JSONB NOT NULL DEFAULT '{}'::jsonb,
    in_canary     BOOLEAN NOT NULL DEFAULT true,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id     UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    ),
    UNIQUE (migration_id, session_id)
);

CREATE INDEX IF NOT EXISTS idx_llm_migration_snapshots_lookup ON llm_migration_snapshots (migration_id, session_id);

ALTER TABLE llm_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE llm_migrations FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_llm_migrations ON llm_migrations;
CREATE POLICY tenant_isolation_llm_migrations ON llm_migrations
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE llm_migration_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE llm_migration_snapshots FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_llm_migration_snapshots ON llm_migration_snapshots;
CREATE POLICY tenant_isolation_llm_migration_snapshots ON llm_migration_snapshots
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);
