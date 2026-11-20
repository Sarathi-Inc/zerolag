-- The gateway's identity data (ADR 0012 §2, #137).
--
-- * tenant_identities maps an identity provider's organisation to a platform tenant.
--   The tenant comes from this mapping, never from a request.
-- * api_keys are service credentials: only a SHA-256 hash of the secret is stored,
--   with a public lookup prefix. Each is bound to its tenant, its grants, and
--   optionally a principal it acts as.
-- * audit_events records every authenticated request: who, how, what, and the
--   outcome. Append-only.
--
-- A request's tenant isn't known until its credential is resolved, so two narrow
-- SECURITY DEFINER functions do that lookup and return only what's needed.

CREATE TABLE tenant_identities (
    tenant_id    uuid        NOT NULL REFERENCES tenants (id),
    issuer       text        NOT NULL CHECK (issuer ~ '^https?://' AND length(issuer) <= 500),
    organization text        NOT NULL CHECK (length(organization) BETWEEN 1 AND 200),
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, issuer, organization)
);
-- One organisation of one issuer is one tenant.
CREATE UNIQUE INDEX tenant_identities_organization ON tenant_identities (issuer, organization);

CREATE TABLE api_keys (
    tenant_id     uuid        NOT NULL REFERENCES tenants (id),
    id            uuid        NOT NULL DEFAULT uuidv7(),
    prefix        text        NOT NULL CHECK (prefix ~ '^[a-z0-9]{12}$'),
    secret_sha256 text        NOT NULL CHECK (secret_sha256 ~ '^[0-9a-f]{64}$'),
    name          text        NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    -- What the key may do: {"roles": [...], "agents": [...] | null,
    -- "connector_actions": [...] | null}. Never more than its creator could grant.
    grants        jsonb       NOT NULL,
    -- The principal it acts as, if any. Otherwise it's a service, never a user.
    principal_id  text        CHECK (length(principal_id) <= 200),
    created_by    text        NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    expires_at    timestamptz,
    revoked_at    timestamptz,
    last_used_at  timestamptz,
    PRIMARY KEY (tenant_id, id)
);
CREATE UNIQUE INDEX api_keys_prefix ON api_keys (prefix);

CREATE TABLE audit_events (
    tenant_id      uuid        NOT NULL REFERENCES tenants (id),
    id             uuid        NOT NULL DEFAULT uuidv7(),
    at             timestamptz NOT NULL DEFAULT now(),
    principal_id   text        NOT NULL,
    principal_kind text        NOT NULL CHECK (principal_kind IN ('user', 'service')),
    credential     text        NOT NULL CHECK (length(credential) <= 100),  -- 'oidc' or a key's ID
    method         text        NOT NULL CHECK (length(method) <= 10),
    path           text        NOT NULL CHECK (length(path) <= 500),
    status         integer     NOT NULL,
    request_id     text        NOT NULL CHECK (length(request_id) <= 100),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX audit_events_at ON audit_events (tenant_id, at);

-- Append-only, like the ledger: rows go only when their tenant is being deleted.
CREATE TRIGGER audit_events_append_only
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION ledger_entries_append_only();

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['tenant_identities', 'api_keys', 'audit_events'] LOOP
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
GRANT SELECT, INSERT, DELETE ON tenant_identities TO agent_builder_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON api_keys TO agent_builder_app;
GRANT SELECT, INSERT, DELETE ON audit_events TO agent_builder_app;

-- The two lookups below run before a tenant is known, as the owner, through these
-- owner-only policies (as `list_tenant_ids` does with `tenant_directory`, 0004).
CREATE POLICY identity_lookup ON tenant_identities FOR SELECT TO agent_builder_owner USING (true);
CREATE POLICY key_lookup ON api_keys FOR SELECT TO agent_builder_owner USING (true);

-- Which tenant an organisation of an issuer belongs to: an active tenant, or none.
CREATE FUNCTION resolve_identity_tenant(token_issuer text, token_organization text)
    RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
AS $$
    SELECT i.tenant_id FROM tenant_identities i JOIN tenants t ON t.id = i.tenant_id
    WHERE i.issuer = token_issuer AND i.organization = token_organization
      AND t.status = 'active'
$$;

-- A key, if its secret's hash matches and it's neither revoked nor expired. The
-- comparison happens here: the stored hash never leaves the database.
CREATE FUNCTION verify_api_key(key_prefix text, key_sha256 text)
    RETURNS TABLE (tenant_id uuid, id uuid, grants jsonb, principal_id text)
    LANGUAGE sql STABLE SECURITY DEFINER
AS $$
    SELECT k.tenant_id, k.id, k.grants, k.principal_id
    FROM api_keys k JOIN tenants t ON t.id = k.tenant_id
    WHERE k.prefix = key_prefix AND k.secret_sha256 = key_sha256
      AND k.revoked_at IS NULL AND (k.expires_at IS NULL OR k.expires_at > now())
      AND t.status = 'active'
$$;

DO $$
BEGIN
    EXECUTE format('ALTER FUNCTION resolve_identity_tenant(text, text) SET search_path = %I, pg_temp',
                   current_schema());
    EXECUTE format('ALTER FUNCTION verify_api_key(text, text) SET search_path = %I, pg_temp',
                   current_schema());
END
$$;
ALTER FUNCTION resolve_identity_tenant(text, text) OWNER TO agent_builder_owner;
ALTER FUNCTION verify_api_key(text, text) OWNER TO agent_builder_owner;
REVOKE EXECUTE ON FUNCTION resolve_identity_tenant(text, text) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION verify_api_key(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_identity_tenant(text, text) TO agent_builder_app;
GRANT EXECUTE ON FUNCTION verify_api_key(text, text) TO agent_builder_app;
