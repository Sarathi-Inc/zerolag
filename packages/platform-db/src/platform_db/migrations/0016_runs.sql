-- The runs index (ADR 0012 §4, #139): what list_runs searches.
--
-- The gateway writes a row when it admits a run; the worker records how it ended.
-- In between, `status` is the last state the gateway saw. The run itself (its journal,
-- output and charges) lives in Temporal and the ledger; this is only the index.

CREATE TABLE runs (
    tenant_id       uuid        NOT NULL REFERENCES tenants (id),
    execution_id    text        NOT NULL CHECK (length(execution_id) BETWEEN 1 AND 200),
    agent_id        text        NOT NULL,
    agent_version   text        NOT NULL,
    principal_id    text        NOT NULL,
    principal_kind  text        NOT NULL CHECK (principal_kind IN ('user', 'service')),
    idempotency_key text        CHECK (length(idempotency_key) <= 200),
    status          text        NOT NULL DEFAULT 'running'
                                CHECK (status IN ('running', 'waiting', 'succeeded', 'failed',
                                                  'cancelled', 'needs_reconciliation')),
    -- Why a run failed or stopped: timeout | cancelled | a canonical error code.
    reason          text        CHECK (length(reason) <= 100),
    deadline_at     timestamptz NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    PRIMARY KEY (tenant_id, execution_id)
);
CREATE INDEX runs_by_principal ON runs (tenant_id, principal_id, created_at DESC);
CREATE INDEX runs_by_agent ON runs (tenant_id, agent_id, created_at DESC);
CREATE INDEX runs_by_status ON runs (tenant_id, status, created_at DESC);

ALTER TABLE runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE runs FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON runs USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());
ALTER TABLE runs OWNER TO agent_builder_owner;
GRANT SELECT ON runs TO agent_builder_readonly;
-- DELETE is for tenant deletion and retention (ADR 0006), which run as the app role.
GRANT SELECT, INSERT, UPDATE, DELETE ON runs TO agent_builder_app;
