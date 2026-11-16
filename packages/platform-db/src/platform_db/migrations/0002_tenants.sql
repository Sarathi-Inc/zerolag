-- Tenants, principals and row-level security (ADR 0007, #75).

-- 1. Roles. Roles belong to the whole cluster, so they're created only if
--    missing. They're NOLOGIN here: operators grant LOGIN and passwords per
--    deployment. No application role may bypass RLS or be a superuser.
DO $$
DECLARE
    name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['agent_builder_owner', 'agent_builder_app', 'agent_builder_readonly']
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS', name);
        ELSIF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = name AND (rolsuper OR rolbypassrls)) THEN
            RAISE EXCEPTION 'role % must not be a superuser or bypass row-level security', name;
        END IF;
    END LOOP;
    EXECUTE format(
        'GRANT USAGE ON SCHEMA %I TO agent_builder_owner, agent_builder_app, agent_builder_readonly',
        current_schema()
    );
END
$$;

-- 2. The tenant of the current transaction, set by trusted platform code with
--    set_config('app.tenant_id', <uuid>, true). A cleared setting reads as '',
--    so an unset or empty tenant matches nothing.
CREATE FUNCTION app_tenant() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$;

-- 3. Tenants. A tenant can see only its own row.
CREATE TABLE tenants (
    id         uuid        PRIMARY KEY DEFAULT uuidv7(),
    name       text        NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    status     text        NOT NULL DEFAULT 'active'
                           CHECK (status IN ('active', 'suspended', 'deleted')),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenants
    USING (id = app_tenant())
    WITH CHECK (id = app_tenant());

-- Creating a tenant is the one write that can't already be inside that tenant.
-- It runs as the owner (still bound by FORCE RLS) with the new tenant set.
CREATE FUNCTION create_tenant(tenant_name text) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    AS $$
DECLARE
    new_id   uuid := uuidv7();
    previous text := current_setting('app.tenant_id', true);
BEGIN
    PERFORM set_config('app.tenant_id', new_id::text, true);
    INSERT INTO tenants (id, name) VALUES (new_id, tenant_name);
    PERFORM set_config('app.tenant_id', coalesce(previous, ''), true);
    RETURN new_id;
END
$$;
DO $$
BEGIN
    -- A SECURITY DEFINER function must not resolve names through the caller's path.
    EXECUTE format(
        'ALTER FUNCTION create_tenant(text) SET search_path = %I, pg_temp', current_schema()
    );
END
$$;
REVOKE EXECUTE ON FUNCTION create_tenant(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION create_tenant(text) TO agent_builder_app;

-- 4. Principals: the users and service identities acting within a tenant.
CREATE TABLE principals (
    tenant_id    uuid        NOT NULL REFERENCES tenants (id),
    id           uuid        NOT NULL DEFAULT uuidv7(),
    kind         text        NOT NULL CHECK (kind IN ('user', 'service')),
    external_id  text        NOT NULL,  -- the identity provider's subject
    display_name text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, kind, external_id)
);
ALTER TABLE principals ENABLE ROW LEVEL SECURITY;
ALTER TABLE principals FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON principals
    USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());

-- 5. The connector operation journal becomes tenant-owned. Its rows are
--    disposable: nothing is in production yet (ADR 0007 §5).
DELETE FROM connector_operations;
ALTER TABLE connector_operations
    ALTER COLUMN tenant_id TYPE uuid USING tenant_id::uuid,
    ALTER COLUMN tenant_id SET NOT NULL,
    ADD FOREIGN KEY (tenant_id) REFERENCES tenants (id),
    DROP CONSTRAINT connector_operations_pkey,
    ADD PRIMARY KEY (tenant_id, operation_id);
DROP INDEX connector_operations_execution;
CREATE INDEX connector_operations_execution ON connector_operations (tenant_id, execution_id);
DROP INDEX connector_operations_attention;
CREATE INDEX connector_operations_attention
    ON connector_operations (tenant_id, status) WHERE status IN ('uncertain', 'manual_review');
ALTER TABLE connector_operations ENABLE ROW LEVEL SECURITY;
ALTER TABLE connector_operations FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON connector_operations
    USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());

-- 6. Ownership and grants. The app may read and write rows, nothing else
--    (no TRUNCATE, DDL or REFERENCES). Tenants are created only via create_tenant.
ALTER TABLE tenants OWNER TO agent_builder_owner;
ALTER TABLE principals OWNER TO agent_builder_owner;
ALTER TABLE connector_operations OWNER TO agent_builder_owner;
ALTER FUNCTION app_tenant() OWNER TO agent_builder_owner;
ALTER FUNCTION create_tenant(text) OWNER TO agent_builder_owner;

GRANT SELECT ON tenants TO agent_builder_app, agent_builder_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON principals, connector_operations TO agent_builder_app;
GRANT SELECT ON principals, connector_operations TO agent_builder_readonly;
