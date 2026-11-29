-- P-06 multi-tenant RLS: tenant_id on every app table plus fail-closed
-- policies. The Alembic wrapper reads this file on upgrade.

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);
ALTER TABLE messages ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);
ALTER TABLE tool_calls ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);
ALTER TABLE memory_audit_log ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);
ALTER TABLE session_branches ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);
ALTER TABLE branch_turns ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);
ALTER TABLE merge_history ADD COLUMN IF NOT EXISTS tenant_id UUID NOT NULL DEFAULT COALESCE(
    NULLIF(current_setting('app.current_tenant', true), '')::uuid,
    '00000000-0000-0000-0000-000000000001'::uuid
);

CREATE INDEX IF NOT EXISTS idx_sessions_tenant_id ON sessions (tenant_id);
CREATE INDEX IF NOT EXISTS idx_messages_tenant_id ON messages (tenant_id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_tenant_id ON tool_calls (tenant_id);

ALTER TABLE sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE sessions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_sessions ON sessions;
CREATE POLICY tenant_isolation_sessions ON sessions
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_messages ON messages;
CREATE POLICY tenant_isolation_messages ON messages
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE tool_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE tool_calls FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_tool_calls ON tool_calls;
CREATE POLICY tenant_isolation_tool_calls ON tool_calls
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE memory_audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_audit_log FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_memory_audit_log ON memory_audit_log;
CREATE POLICY tenant_isolation_memory_audit_log ON memory_audit_log
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE session_branches ENABLE ROW LEVEL SECURITY;
ALTER TABLE session_branches FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_session_branches ON session_branches;
CREATE POLICY tenant_isolation_session_branches ON session_branches
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE branch_turns ENABLE ROW LEVEL SECURITY;
ALTER TABLE branch_turns FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_branch_turns ON branch_turns;
CREATE POLICY tenant_isolation_branch_turns ON branch_turns
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);

ALTER TABLE merge_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE merge_history FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_merge_history ON merge_history;
CREATE POLICY tenant_isolation_merge_history ON merge_history
    USING (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid);
