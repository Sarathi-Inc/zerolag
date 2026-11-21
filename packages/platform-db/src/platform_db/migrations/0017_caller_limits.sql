-- Limits per caller and per tenant (ADR 0012 §6, #140).
--
-- * tenant_limits: set by an operator, read by the gateway. Requests a minute for each
--   caller (an API key, or a member), the most runs a tenant may have active at once,
--   and the plan's limits, which can only tighten a spec's. A tenant without a row
--   gets the gateway's defaults.
-- * caller_buckets: one token bucket per caller, refilled on read.
-- The active-run cap is counted from the runs index, when a run is admitted.

CREATE TABLE tenant_limits (
    tenant_id           uuid             PRIMARY KEY REFERENCES tenants (id),
    requests_per_minute double precision CHECK (requests_per_minute > 0),
    max_active_runs     integer          CHECK (max_active_runs > 0),
    plan                jsonb            NOT NULL DEFAULT '{}'::jsonb
                                         CHECK (jsonb_typeof(plan) = 'object'),
    updated_at          timestamptz      NOT NULL DEFAULT now()
);

CREATE TABLE caller_buckets (
    tenant_id   uuid             NOT NULL REFERENCES tenants (id),
    caller      text             NOT NULL CHECK (length(caller) BETWEEN 1 AND 250),
    tokens      double precision NOT NULL,
    refilled_at timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, caller)
);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['tenant_limits', 'caller_buckets'] LOOP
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
-- The app reads a tenant's limits; operators set them. DELETE is for tenant deletion.
GRANT SELECT, DELETE ON tenant_limits TO agent_builder_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON caller_buckets TO agent_builder_app;
