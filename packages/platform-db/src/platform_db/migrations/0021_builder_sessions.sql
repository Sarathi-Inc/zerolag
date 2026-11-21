-- Builder sessions (ADR 0013 §3, #162): the index of a tenant's chat-builder sessions.
--
-- A session itself is a Temporal workflow: its conversation, requirements, draft and
-- results live there, durably. This is what lists them, and what they've cost.

CREATE TABLE builder_sessions (
    tenant_id     uuid           NOT NULL REFERENCES tenants (id),
    id            text           NOT NULL CHECK (length(id) BETWEEN 1 AND 200),
    principal_id  text           NOT NULL,
    title         text           CHECK (length(title) <= 200),
    status        text           NOT NULL DEFAULT 'open'
                                 CHECK (status IN ('open', 'published', 'closed')),
    turns         integer        NOT NULL DEFAULT 0,
    cost_credits  numeric(18, 6) NOT NULL DEFAULT 0,
    published     text,          -- agent_id@version, once published
    created_at    timestamptz    NOT NULL DEFAULT now(),
    updated_at    timestamptz    NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX builder_sessions_by_principal ON builder_sessions (tenant_id, principal_id, updated_at DESC);

ALTER TABLE builder_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE builder_sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON builder_sessions USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());
ALTER TABLE builder_sessions OWNER TO agent_builder_owner;
GRANT SELECT ON builder_sessions TO agent_builder_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON builder_sessions TO agent_builder_app;
