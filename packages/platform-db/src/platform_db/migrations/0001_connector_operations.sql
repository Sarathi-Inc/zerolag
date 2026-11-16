-- The connector operation journal (technical guide §10, #56), moved here from
-- create-on-connect. #75 makes it tenant-owned (tenant_id NOT NULL, RLS).

CREATE TABLE connector_operations (
    operation_id       text PRIMARY KEY,
    tenant_id          text,
    execution_id       text        NOT NULL,
    instance           text        NOT NULL,
    node_id            text        NOT NULL,
    connection_id      text,
    connector          text        NOT NULL,
    action             text        NOT NULL,
    idempotency_key    text        NOT NULL,
    request_hash       text        NOT NULL,
    status             text        NOT NULL CHECK (status IN (
                           'prepared', 'submitted', 'confirmed', 'uncertain',
                           'reconciling', 'failed', 'manual_review')),
    provider_reference text,
    response           jsonb,
    error              jsonb,
    attempts           integer     NOT NULL DEFAULT 0,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX connector_operations_execution ON connector_operations (execution_id);

-- Operations an operator must look at.
CREATE INDEX connector_operations_attention
    ON connector_operations (status) WHERE status IN ('uncertain', 'manual_review');
