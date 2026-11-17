-- Connections: a tenant's authorised accounts at a provider (ADR 0009 §5, #99).
--
-- No secret is ever stored here. Tokens, API keys and the PKCE verifier live in
-- OpenBao KV v2 at connections/<tenant>/<connection>; this table holds only
-- what's safe to show and to query: who owns the connection, what it may do,
-- and whether it works.

CREATE TABLE connections (
    tenant_id          uuid        NOT NULL REFERENCES tenants (id),
    id                 uuid        NOT NULL DEFAULT uuidv7(),
    connector_id       text        NOT NULL CHECK (connector_id ~ '^[a-z][a-z0-9_]{0,62}$'),
    auth_type          text        NOT NULL CHECK (auth_type IN ('oauth2', 'api_key', 'basic')),
    display_name       text        NOT NULL CHECK (length(display_name) BETWEEN 1 AND 200),
    -- Ownership: one principal's own connection, or the tenant's (owner NULL).
    -- A tenant connection can be limited to some principals (shared_with);
    -- NULL means every principal in the tenant may use it.
    owner_principal_id text,
    shared_with        text[],
    created_by         text        NOT NULL,
    scopes             text[]      NOT NULL DEFAULT '{}',
    status             text        NOT NULL DEFAULT 'pending'
                                   CHECK (status IN ('pending', 'active', 'needs_reauth',
                                                     'revoked', 'error')),
    status_reason      text        CHECK (length(status_reason) <= 500),
    health             text        NOT NULL DEFAULT 'unknown'
                                   CHECK (health IN ('unknown', 'healthy', 'failing')),
    -- When the current access token expires (not a secret; drives refresh).
    access_expires_at  timestamptz,
    -- A pending OAuth authorisation: the SHA-256 of its `state`, and its deadline.
    auth_state_hash    text,
    auth_expires_at    timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    last_refreshed_at  timestamptz,
    last_used_at       timestamptz,
    revoked_at         timestamptz,
    PRIMARY KEY (tenant_id, id),
    CHECK (owner_principal_id IS NULL OR shared_with IS NULL),
    CHECK ((auth_state_hash IS NULL) = (auth_expires_at IS NULL))
);
CREATE UNIQUE INDEX connections_auth_state
    ON connections (tenant_id, auth_state_hash) WHERE auth_state_hash IS NOT NULL;
CREATE INDEX connections_owner ON connections (tenant_id, owner_principal_id);
CREATE INDEX connections_connector ON connections (tenant_id, connector_id, status);

ALTER TABLE connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE connections FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON connections
    USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());
ALTER TABLE connections OWNER TO agent_builder_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON connections TO agent_builder_app;
GRANT SELECT ON connections TO agent_builder_readonly;
