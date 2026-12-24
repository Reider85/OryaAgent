-- OryaAgent PostgreSQL schema (M-03) — canonical, full state for fresh installs.
-- Incremental changes live in app/db/migrations/*.sql (applied by app.db.migrate).
-- LangGraph checkpoint tables (checkpoints, checkpoint_blobs, ...) are created
-- and migrated separately by AsyncPostgresSaver.setup() — see app/db/checkpoints.py.

-- pgcrypto: pgp_sym_encrypt/pgp_sym_decrypt for session-log encryption at
-- rest (A-05). Created unconditionally; used only when
-- ORYA_SESSION_LOG_ENCRYPTION_ENABLED=true (see app/db/session_log.py).
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Sessions: one row per chat session (metadata for list views; events in messages).
CREATE TABLE IF NOT EXISTS sessions (
    session_id       TEXT PRIMARY KEY,
    title            TEXT,
    provider         TEXT,
    model            TEXT,
    status           TEXT NOT NULL DEFAULT 'active'
                     CHECK (status IN ('active', 'closed', 'aborted')),
    -- P-41: persistent agent mode (build / plan / architect); existing rows
    -- receive 'build' via the column default.
    agent_mode       TEXT NOT NULL DEFAULT 'build'
                     CHECK (agent_mode IN ('architect', 'plan', 'build')),
    working_dir      TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    metadata         JSONB NOT NULL DEFAULT '{}'::jsonb,
    tenant_id        UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    ),
    -- P-07: sticky A/B assignment, captured at session creation.
    experiment_id    TEXT,
    experiment_variant TEXT
);

-- P-07: experiment definitions (admin UI writes these; JSON fallback keeps
-- dev/tests working without a database). variants is a list of
-- {name, weight, model, provider, prompt_version}; sequential_config holds
-- {alpha, power, min_samples}.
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

-- P-07: one row per scored turn; daily per-variant metrics aggregate these.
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

-- P-10: LLM migrations. One row per model/provider rollout; phase_pct is the
-- current canary ramp (0 = not started, 1/5/25/50/100 = live traffic share).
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

-- P-10: one lazy snapshot per session on its first canary turn. The stored
-- model/provider are restored verbatim when the migration is rolled back.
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

-- Messages: typed, query-friendly log of every model-visible message (M-14).
-- seq is the monotonically increasing position within the session.
CREATE TABLE IF NOT EXISTS messages (
    id           BIGSERIAL PRIMARY KEY,
    session_id   TEXT NOT NULL REFERENCES sessions (session_id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
    content      TEXT NOT NULL DEFAULT '',
    tool_calls   JSONB,
    tool_call_id TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id    UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    ),
    UNIQUE (session_id, seq)
);

-- Tool calls: audit of every tool invocation (args, result, approval, timing).
CREATE TABLE IF NOT EXISTS tool_calls (
    id          BIGSERIAL PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES sessions (session_id) ON DELETE CASCADE,
    message_id  BIGINT REFERENCES messages (id) ON DELETE SET NULL,
    call_id     TEXT NOT NULL,
    tool_name   TEXT NOT NULL,
    args        JSONB NOT NULL DEFAULT '{}'::jsonb,
    result      TEXT,
    outcome     TEXT NOT NULL DEFAULT 'success'
                CHECK (outcome IN ('success', 'error', 'denied', 'aborted', 'timeout')),
    approved_by TEXT,
    duration_ms INTEGER,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id   UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    )
);

-- Memory audit log: every L0 memory operation (append/read/compact), M-22/M-25/M-27.
CREATE TABLE IF NOT EXISTS memory_audit_log (
    id              BIGSERIAL PRIMARY KEY,
    ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor           TEXT NOT NULL DEFAULT 'user',
    action          TEXT NOT NULL,
    file            TEXT NOT NULL,
    content_preview TEXT,
    reason          TEXT,
    session_id      TEXT,
    tenant_id       UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    )
);

CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages (session_id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_session_id ON tool_calls (session_id);
CREATE INDEX IF NOT EXISTS idx_memory_audit_log_ts ON memory_audit_log (ts);

-- Branch-specific tables (B-09): optimized for branch operations and relationships
-- Sessions branches: tracks parent-child relationships and branch metadata
CREATE TABLE IF NOT EXISTS session_branches (
    branch_id          TEXT PRIMARY KEY,
    parent_session_id  TEXT NOT NULL REFERENCES sessions (session_id) ON DELETE CASCADE,
    parent_turn_id     TEXT,
    branch_name        TEXT NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_activity_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    status             TEXT NOT NULL DEFAULT 'active'
                     CHECK (status IN ('active', 'merged', 'closed', 'archived')),
    metadata           JSONB NOT NULL DEFAULT '{}'::jsonb,
    tenant_id          UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    ),
    INDEX idx_session_branches_parent_session_id (parent_session_id),
    INDEX idx_session_branches_status (status),
    INDEX idx_session_branches_created_at (created_at)
);

-- Branch turns: tracks turns specific to branches for efficient querying
CREATE TABLE IF NOT EXISTS branch_turns (
    turn_id           BIGSERIAL PRIMARY KEY,
    branch_id         TEXT NOT NULL REFERENCES session_branches (branch_id) ON DELETE CASCADE,
    original_turn_id  BIGINT,  -- References the original turn in parent session if copied
    turn_number       INTEGER NOT NULL,
    messages          JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_calls        JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (branch_id, turn_number),
    tenant_id         UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    ),
    INDEX idx_branch_turns_branch_id (branch_id),
    INDEX idx_branch_turns_turn_number (branch_id, turn_number)
);

-- Merge history: tracks all merge operations for audit and recovery
CREATE TABLE IF NOT EXISTS merge_history (
    merge_id          BIGSERIAL PRIMARY KEY,
    target_session_id TEXT NOT NULL REFERENCES sessions (session_id) ON DELETE CASCADE,
    source_session_id TEXT NOT NULL REFERENCES session_branches (branch_id) ON DELETE CASCADE,
    merge_strategy    TEXT NOT NULL,
    conflict_resolution TEXT NOT NULL,
    merged_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    merged_turns_count INTEGER NOT NULL DEFAULT 0,
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
    tenant_id         UUID NOT NULL DEFAULT COALESCE(
        NULLIF(current_setting('app.current_tenant', true), '')::uuid,
        '00000000-0000-0000-0000-000000000001'::uuid
    ),
    INDEX idx_merge_history_target_session_id (target_session_id),
    INDEX idx_merge_history_source_session_id (source_session_id),
    INDEX idx_merge_history_merged_at (merged_at)
);

-- Branch-specific indexes for performance optimization
CREATE INDEX IF NOT EXISTS idx_session_branches_parent_turn_id ON session_branches (parent_turn_id);
CREATE INDEX IF NOT EXISTS idx_branch_turns_original_turn_id ON branch_turns (original_turn_id);
CREATE INDEX IF NOT EXISTS idx_merge_history_merge_strategy ON merge_history (merge_strategy);

-- P-06: tenant isolation. FORCE is required because the app connects as the
-- table owner, which otherwise bypasses RLS. An unset/empty GUC matches no
-- row (fail-closed); INSERTs take the current tenant from the column default.
CREATE INDEX IF NOT EXISTS idx_sessions_tenant_id ON sessions (tenant_id);
CREATE INDEX IF NOT EXISTS idx_messages_tenant_id ON messages (tenant_id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_tenant_id ON tool_calls (tenant_id);

ALTER TABLE sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_sessions ON sessions
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_messages ON messages
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE tool_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE tool_calls FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_tool_calls ON tool_calls
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE memory_audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_audit_log FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_memory_audit_log ON memory_audit_log
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE session_branches ENABLE ROW LEVEL SECURITY;
ALTER TABLE session_branches FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_session_branches ON session_branches
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE branch_turns ENABLE ROW LEVEL SECURITY;
ALTER TABLE branch_turns FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_branch_turns ON branch_turns
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE merge_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE merge_history FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_merge_history ON merge_history
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

-- P-07: A/B experiments and their per-turn events follow the same isolation.
CREATE INDEX IF NOT EXISTS idx_experiment_events_day ON experiment_events (experiment_id, variant, day);
CREATE INDEX IF NOT EXISTS idx_experiment_events_session ON experiment_events (session_id);

ALTER TABLE experiments ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiments FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_experiments ON experiments
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE experiment_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_experiment_events ON experiment_events
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

-- P-10: model migrations and their per-session snapshots follow the same
-- tenant isolation as the P-07 tables.
CREATE INDEX IF NOT EXISTS idx_llm_migration_snapshots_lookup ON llm_migration_snapshots (migration_id, session_id);

ALTER TABLE llm_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE llm_migrations FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_llm_migrations ON llm_migrations
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE llm_migration_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE llm_migration_snapshots FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_llm_migration_snapshots ON llm_migration_snapshots
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);
