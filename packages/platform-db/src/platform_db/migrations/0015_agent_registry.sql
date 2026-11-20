-- Published agents and their connection bindings (ADR 0012 §3, #138).
--
-- * agents: one row per published version. The spec was strictly validated, its
--   models priced and allowed, and its package built and signed before the row was
--   written. A version never changes: the spec, its digest and its package are fixed.
-- * agent_bindings: which connection each of an agent's spec connectors uses, set by
--   the tenant's administrators. A run's input can never name a connection (#22).

CREATE TABLE agents (
    tenant_id     uuid        NOT NULL REFERENCES tenants (id),
    agent_id      text        NOT NULL CHECK (agent_id ~ '^[a-z][a-z0-9_-]{2,62}$'),
    version       text        NOT NULL CHECK (length(version) BETWEEN 1 AND 64),
    spec          jsonb       NOT NULL,
    spec_digest   text        NOT NULL CHECK (spec_digest ~ '^sha256:[0-9a-f]{64}$'),
    -- The signed package, by digest. NULL only where the deployment builds no packages
    -- (development): those runs use the spec directly.
    package       text        CHECK (package LIKE '%@sha256:%'),
    status        text        NOT NULL DEFAULT 'published' CHECK (status IN ('published', 'retired')),
    published_by  text        NOT NULL,
    published_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, agent_id, version)
);
CREATE INDEX agents_latest ON agents (tenant_id, agent_id, published_at DESC);

-- A published version is immutable: only its status may change (to retire it).
CREATE FUNCTION agents_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.spec IS DISTINCT FROM OLD.spec OR NEW.spec_digest IS DISTINCT FROM OLD.spec_digest
       OR NEW.package IS DISTINCT FROM OLD.package OR NEW.version IS DISTINCT FROM OLD.version
       OR NEW.agent_id IS DISTINCT FROM OLD.agent_id OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
    THEN
        RAISE EXCEPTION 'a published agent version never changes: publish a new version'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER agents_immutable BEFORE UPDATE ON agents
    FOR EACH ROW EXECUTE FUNCTION agents_immutable();
ALTER FUNCTION agents_immutable() OWNER TO agent_builder_owner;

CREATE TABLE agent_bindings (
    tenant_id     uuid        NOT NULL REFERENCES tenants (id),
    agent_id      text        NOT NULL,
    connector     text        NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_]{0,62}$'),
    connection_id uuid        NOT NULL,
    set_by        text        NOT NULL,
    set_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, agent_id, connector),
    FOREIGN KEY (tenant_id, connection_id) REFERENCES connections (tenant_id, id)
);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['agents', 'agent_bindings'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = app_tenant()) '
            'WITH CHECK (tenant_id = app_tenant())', t);
        EXECUTE format('ALTER TABLE %I OWNER TO agent_builder_owner', t);
        EXECUTE format('GRANT SELECT ON %I TO agent_builder_readonly', t);
    END LOOP;
END;
$$;
GRANT SELECT, INSERT, UPDATE, DELETE ON agents, agent_bindings TO agent_builder_app;
