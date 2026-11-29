-- P-07 A/B framework: experiment definitions, per-turn events and the sticky
-- assignment columns on sessions. Idempotent; read by the Alembic wrapper.

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS experiment_id TEXT;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS experiment_variant TEXT;

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id     TEXT PRIMARY KEY,
    name              TEXT NOT NULL DEFAULT '',
    description       TEXT NOT NULL DEFAULT '',
    enabled           BOOLEAN NOT NULL DEFAULT true,
    sticky_salt       TEXT NOT NULL DEFAULT '',
    variants          JSONB NOT NULL DEFAULT '[]'::jsonb,
    sequential_config JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id         UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    )
);

CREATE TABLE IF NOT EXISTS experiment_events (
    id            BIGSERIAL PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES sessions (session_id) ON DELETE CASCADE,
    experiment_id TEXT NOT NULL,
    variant       TEXT NOT NULL,
    sticky_key_hash TEXT NOT NULL DEFAULT '',
    day           DATE NOT NULL DEFAULT CURRENT_DATE,
    success       BOOLEAN,
    cost_usd      NUMERIC(12, 6) NOT NULL DEFAULT 0,
    steps         INTEGER NOT NULL DEFAULT 0,
    satisfaction  INTEGER CHECK (satisfaction IS NULL OR satisfaction IN (-1, 1)),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id     UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    )
);

CREATE INDEX IF NOT EXISTS idx_experiment_events_day ON experiment_events (experiment_id, variant, day);
CREATE INDEX IF NOT EXISTS idx_experiment_events_session ON experiment_events (session_id);

ALTER TABLE experiments ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiments FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_experiments ON experiments;
CREATE POLICY tenant_isolation_experiments ON experiments
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE experiment_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_experiment_events ON experiment_events;
CREATE POLICY tenant_isolation_experiment_events ON experiment_events
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);
