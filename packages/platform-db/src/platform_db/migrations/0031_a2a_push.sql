-- A2A push notifications (ADR 0016 §6, amended in #214).
--
-- * a2a_push_configs: where a caller wants a task's updates sent. One task (a run) may
--   have a few; each is its caller's own. What the client gave to authenticate the
--   notifications (its token, its credentials) is sealed: encrypted by the gateway with
--   the tenant's key, bound to tenant, task and config, read only by the worker that
--   sends them. The scheme alone is kept in the clear, to show back.
-- * a2a_push_deliveries: one row per update per config, and its delivery log, as
--   webhook_deliveries is for webhooks. A notification carries the task's state, never
--   its output: a client reads that with GetTask, which checks its access then.

CREATE TABLE a2a_push_configs (
    tenant_id   uuid        NOT NULL REFERENCES tenants (id),
    run_id      text        NOT NULL CHECK (length(run_id) BETWEEN 1 AND 200),
    id          text        NOT NULL CHECK (length(id) BETWEEN 1 AND 200),
    owner_id    text        NOT NULL,
    agent_id    text        NOT NULL,
    context_id  text,
    url         text        NOT NULL CHECK (length(url) BETWEEN 8 AND 2000),
    auth_scheme text        CHECK (length(auth_scheme) <= 100),
    sealed      bytea,      -- {"token", "credentials"}, sealed; NULL when neither was given
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, run_id, id)
);
CREATE INDEX a2a_push_configs_owner ON a2a_push_configs (tenant_id, owner_id);
CREATE INDEX a2a_push_configs_expiry ON a2a_push_configs (tenant_id, expires_at);

CREATE TABLE a2a_push_deliveries (
    tenant_id    uuid        NOT NULL REFERENCES tenants (id),
    id           text        NOT NULL CHECK (length(id) BETWEEN 1 AND 100),
    run_id       text        NOT NULL,
    config_id    text        NOT NULL,
    event_id     text        NOT NULL CHECK (length(event_id) BETWEEN 1 AND 300),
    event_type   text        NOT NULL,
    payload      jsonb       NOT NULL,  -- the StreamResponse: the task's state, no output
    status       text        NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending', 'delivered', 'failed')),
    attempts     integer     NOT NULL DEFAULT 0,
    last_status  integer,
    last_error   text        CHECK (length(last_error) <= 500),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, run_id, config_id, event_id),
    FOREIGN KEY (tenant_id, run_id, config_id)
        REFERENCES a2a_push_configs (tenant_id, run_id, id) ON DELETE CASCADE
);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['a2a_push_configs', 'a2a_push_deliveries'] LOOP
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
GRANT SELECT, INSERT, UPDATE, DELETE ON a2a_push_configs, a2a_push_deliveries TO agent_builder_app;
