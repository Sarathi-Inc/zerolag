-- Agent memory: small, approved facts and preferences (technical guide §12, #77).
-- Not transcripts: content is capped, and only categories in the agent's memory
-- policy can be written (checked by platform_db.memory before the insert).

CREATE TABLE memories (
    tenant_id    uuid        NOT NULL REFERENCES tenants (id),
    id           uuid        NOT NULL DEFAULT uuidv7(),
    -- owner scope: who the memory is about, and which agent may use it
    principal_id text        NOT NULL,
    agent_id     text        NOT NULL,
    category     text        NOT NULL CHECK (category ~ '^[a-z][a-z0-9_]{0,62}$'),
    content      text        NOT NULL CHECK (length(content) BETWEEN 1 AND 2000),
    -- provenance
    source       text        NOT NULL CHECK (source IN ('agent', 'user', 'import')),
    execution_id text,
    node_id      text,
    operation_id text,        -- makes a retried agent write a no-op (ADR 0008)
    confidence   double precision CHECK (confidence BETWEEN 0 AND 1),
    -- consequential writes wait for the user's confirmation before they're used
    status       text        NOT NULL DEFAULT 'active'
                             CHECK (status IN ('active', 'pending_confirmation')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    corrected_at timestamptz,
    expires_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, operation_id)
);
CREATE INDEX memories_scope
    ON memories (tenant_id, principal_id, agent_id, category, created_at DESC);
CREATE INDEX memories_expiry ON memories (tenant_id, expires_at);

ALTER TABLE memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE memories FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON memories
    USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());
ALTER TABLE memories OWNER TO agent_builder_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON memories TO agent_builder_app;
GRANT SELECT ON memories TO agent_builder_readonly;

-- Platform jobs (memory expiry now; retention and billing later) visit every
-- tenant, each inside its own tenant transaction, so RLS still applies to the
-- data. They need the list of tenant IDs, and only that: this function returns
-- IDs, never names or other columns. It's the one cross-tenant read (ADR 0007
-- resolved question 3), through a policy that only its owner can use.
CREATE POLICY tenant_directory ON tenants FOR SELECT TO agent_builder_owner USING (true);

CREATE FUNCTION list_tenant_ids() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    AS $$ SELECT id FROM tenants WHERE status <> 'deleted' ORDER BY id $$;
DO $$
BEGIN
    EXECUTE format(
        'ALTER FUNCTION list_tenant_ids() SET search_path = %I, pg_temp', current_schema()
    );
END
$$;
ALTER FUNCTION list_tenant_ids() OWNER TO agent_builder_owner;
REVOKE EXECUTE ON FUNCTION list_tenant_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION list_tenant_ids() TO agent_builder_app;
