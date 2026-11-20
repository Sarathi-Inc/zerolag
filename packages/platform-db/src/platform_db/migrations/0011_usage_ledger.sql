-- The usage ledger (ADR 0011 §4, #126): credit accounts, an append-only ledger, a
-- reservation per billable operation, and idempotent usage events.
--
-- Amounts are integer micro-credits (1 credit = 1 000 000), so no rounding drifts.
--
-- * A reservation holds an operation's maximum cost before it starts. Holding is one
--   conditional UPDATE of the account row (held + amount <= balance), so concurrent
--   reservations can't overdraw the account (#29).
-- * A usage event is unique per tenant by its key (the provider's event ID, or our
--   operation ID), so a duplicate delivery charges nothing (#30).
-- * Settling charges the actual cost and releases the rest of the hold (#31).
-- * ledger_entries is append-only: corrections are new entries (adjustments). Rows
--   can be removed only while their tenant is being deleted.
-- * Every entry names its tenant, payer account, agent version, execution, node,
--   operation and provider event, where it has them (#33).

CREATE TABLE credit_accounts (
    tenant_id   uuid        NOT NULL REFERENCES tenants (id),
    id          uuid        NOT NULL DEFAULT uuidv7(),
    -- Who pays through it. V1: the tenant (owner pays, ADR 0011 §5).
    kind        text        NOT NULL DEFAULT 'tenant' CHECK (kind IN ('tenant')),
    -- Kept by the ledger's own statements, in the same transaction as each entry or
    -- hold: balance = the sum of the account's entries; held = open reservations.
    balance     bigint      NOT NULL DEFAULT 0,
    held        bigint      NOT NULL DEFAULT 0 CHECK (held >= 0),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);
CREATE UNIQUE INDEX credit_accounts_one_per_tenant ON credit_accounts (tenant_id) WHERE kind = 'tenant';

CREATE TABLE reservations (
    tenant_id      uuid        NOT NULL,
    id             uuid        NOT NULL DEFAULT uuidv7(),
    account_id     uuid        NOT NULL,
    operation_id   text        NOT NULL CHECK (length(operation_id) BETWEEN 1 AND 200),
    amount         bigint      NOT NULL CHECK (amount >= 0),
    status         text        NOT NULL DEFAULT 'held'
                               CHECK (status IN ('held', 'pending', 'settled', 'released')),
    kind           text        NOT NULL CHECK (kind IN ('model', 'connector', 'other')),
    execution_id   text,
    agent_id       text,
    agent_version  text,
    node_id        text,
    attempt        integer,
    created_at     timestamptz NOT NULL DEFAULT now(),
    closed_at      timestamptz,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, account_id) REFERENCES credit_accounts (tenant_id, id),
    CHECK ((status IN ('settled', 'released')) = (closed_at IS NOT NULL))
);
CREATE UNIQUE INDEX reservations_operation ON reservations (tenant_id, operation_id);
CREATE INDEX reservations_open ON reservations (tenant_id, account_id) WHERE status IN ('held', 'pending');
CREATE INDEX reservations_execution ON reservations (tenant_id, execution_id);

CREATE TABLE usage_events (
    tenant_id      uuid        NOT NULL,
    key            text        NOT NULL CHECK (length(key) BETWEEN 1 AND 300),
    reservation_id uuid        NOT NULL,
    provider       text,
    model_id       text,
    input_tokens   integer     CHECK (input_tokens >= 0),
    output_tokens  integer     CHECK (output_tokens >= 0),
    estimated      boolean     NOT NULL DEFAULT false,
    cost           bigint      NOT NULL CHECK (cost >= 0),
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, key),
    FOREIGN KEY (tenant_id, reservation_id) REFERENCES reservations (tenant_id, id)
);

CREATE TABLE ledger_entries (
    tenant_id          uuid        NOT NULL,
    id                 uuid        NOT NULL DEFAULT uuidv7(),
    account_id         uuid        NOT NULL,
    kind               text        NOT NULL CHECK (kind IN ('grant', 'usage', 'adjustment')),
    -- Signed: grants add, usage subtracts, adjustments either way.
    amount             bigint      NOT NULL,
    reason             text        CHECK (length(reason) <= 500),
    -- Idempotency for grants and adjustments: the caller's own key.
    key                text        CHECK (length(key) <= 300),
    reservation_id     uuid,
    usage_event_key    text,
    operation_id       text,
    execution_id       text,
    agent_id           text,
    agent_version      text,
    node_id            text,
    provider_event_id  text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, account_id) REFERENCES credit_accounts (tenant_id, id),
    FOREIGN KEY (tenant_id, reservation_id) REFERENCES reservations (tenant_id, id),
    CHECK (kind <> 'usage' OR (amount <= 0 AND reservation_id IS NOT NULL AND usage_event_key IS NOT NULL)),
    CHECK (kind <> 'grant' OR amount > 0)
);
CREATE UNIQUE INDEX ledger_entries_key ON ledger_entries (tenant_id, key) WHERE key IS NOT NULL;
CREATE UNIQUE INDEX ledger_entries_usage ON ledger_entries (tenant_id, usage_event_key) WHERE usage_event_key IS NOT NULL;
CREATE INDEX ledger_entries_account ON ledger_entries (tenant_id, account_id, created_at);
CREATE INDEX ledger_entries_execution ON ledger_entries (tenant_id, execution_id);

-- Append-only: no edits, and no deletes except while the tenant is being deleted.
CREATE FUNCTION ledger_entries_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND EXISTS (
        SELECT 1 FROM tenants WHERE id = OLD.tenant_id AND status IN ('deleting', 'deleted')
    ) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'ledger entries are append-only: record an adjustment instead'
        USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE TRIGGER ledger_entries_append_only
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_entries_append_only();

-- The same for usage events: a recorded charge is never rewritten.
CREATE TRIGGER usage_events_append_only
    BEFORE UPDATE OR DELETE ON usage_events
    FOR EACH ROW EXECUTE FUNCTION ledger_entries_append_only();

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['credit_accounts', 'reservations', 'usage_events', 'ledger_entries'] LOOP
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
ALTER FUNCTION ledger_entries_append_only() OWNER TO agent_builder_owner;
-- What the app may do: accounts and holds change; events and entries are only added.
GRANT SELECT, INSERT, UPDATE, DELETE ON credit_accounts, reservations TO agent_builder_app;
GRANT SELECT, INSERT, DELETE ON usage_events, ledger_entries TO agent_builder_app;
