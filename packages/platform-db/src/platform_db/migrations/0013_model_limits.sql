-- Limits across workers (ADR 0011 §6, #129), in the platform database: no Redis.
--
-- * provider_limits: what each model provider may take, set by the operator.
--   Platform-wide: provider names and numbers, no tenant data.
-- * provider_leases: calls in flight per provider, as expiring leases. A worker that
--   dies mid-call can't hold a slot forever.
-- * provider_buckets: a token bucket per provider, refilled on read.
-- * credit_budgets: a tenant's daily and monthly spending limits, checked in the
--   same locked transaction as each ledger hold.

CREATE TABLE provider_limits (
    provider            text        PRIMARY KEY CHECK (provider ~ '^[a-z][a-z0-9_]{0,62}$'),
    max_concurrent      integer     CHECK (max_concurrent > 0),
    requests_per_minute double precision CHECK (requests_per_minute > 0),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE provider_buckets (
    provider    text             PRIMARY KEY REFERENCES provider_limits (provider) ON DELETE CASCADE,
    tokens      double precision NOT NULL,
    refilled_at timestamptz      NOT NULL DEFAULT now()
);

CREATE TABLE provider_leases (
    provider    text        NOT NULL REFERENCES provider_limits (provider) ON DELETE CASCADE,
    id          uuid        NOT NULL DEFAULT uuidv7(),
    expires_at  timestamptz NOT NULL,
    PRIMARY KEY (provider, id)
);
CREATE INDEX provider_leases_live ON provider_leases (provider, expires_at);

CREATE TABLE credit_budgets (
    tenant_id     uuid        NOT NULL REFERENCES tenants (id) PRIMARY KEY,
    daily_limit   bigint      CHECK (daily_limit >= 0),    -- micro-credits
    monthly_limit bigint      CHECK (monthly_limit >= 0),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE credit_budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE credit_budgets FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON credit_budgets
    USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());

ALTER TABLE provider_limits OWNER TO agent_builder_owner;
ALTER TABLE provider_buckets OWNER TO agent_builder_owner;
ALTER TABLE provider_leases OWNER TO agent_builder_owner;
ALTER TABLE credit_budgets OWNER TO agent_builder_owner;
-- The app reads the limits and takes and returns slots; operators set the limits.
GRANT SELECT ON provider_limits TO agent_builder_app, agent_builder_readonly;
GRANT SELECT, INSERT, UPDATE ON provider_buckets TO agent_builder_app;
GRANT SELECT, INSERT, DELETE ON provider_leases TO agent_builder_app;
GRANT SELECT ON provider_buckets, provider_leases TO agent_builder_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON credit_budgets TO agent_builder_app;
GRANT SELECT ON credit_budgets TO agent_builder_readonly;
