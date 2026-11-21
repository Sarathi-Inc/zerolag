-- Webhooks (ADR 0012 §7, #142, acceptance #27).
--
-- * webhooks: a tenant's destinations, and the events each wants. The signing secret
--   isn't here: it's in OpenBao (the `webhooks` mount), written by the gateway, read by
--   the workers.
-- * webhook_deliveries: one row per event per destination, and the delivery log: its
--   attempts, the last status and error, and when it was delivered or given up on.

CREATE TABLE webhooks (
    tenant_id      uuid        NOT NULL REFERENCES tenants (id),
    id             uuid        NOT NULL DEFAULT uuidv7(),
    url            text        NOT NULL CHECK (length(url) BETWEEN 8 AND 2000),
    events         text[]      NOT NULL CHECK (cardinality(events) > 0 AND events <@ ARRAY[
                                   'run.finished', 'run.waiting_for_approval',
                                   'run.needs_reconciliation']::text[]),
    include_output boolean     NOT NULL DEFAULT false,
    status         text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_by     text        NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE webhook_deliveries (
    tenant_id     uuid        NOT NULL REFERENCES tenants (id),
    id            text        NOT NULL CHECK (length(id) BETWEEN 1 AND 100),
    webhook_id    uuid        NOT NULL,
    event_id      text        NOT NULL CHECK (length(event_id) BETWEEN 1 AND 300),
    event_type    text        NOT NULL,
    execution_id  text        NOT NULL,
    payload       jsonb       NOT NULL,
    status        text        NOT NULL DEFAULT 'pending'
                              CHECK (status IN ('pending', 'delivered', 'failed')),
    attempts      integer     NOT NULL DEFAULT 0,
    last_status   integer,
    last_error    text        CHECK (length(last_error) <= 500),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, webhook_id, event_id),
    FOREIGN KEY (tenant_id, webhook_id) REFERENCES webhooks (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX webhook_deliveries_log ON webhook_deliveries (tenant_id, webhook_id, created_at DESC);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['webhooks', 'webhook_deliveries'] LOOP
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
GRANT SELECT, INSERT, UPDATE, DELETE ON webhooks, webhook_deliveries TO agent_builder_app;
