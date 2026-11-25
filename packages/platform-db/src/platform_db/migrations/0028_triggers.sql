-- Triggers (ADR 0018, #241): agents that start themselves.
--
-- A trigger is declared by an agent's spec and turned on by a person, its owner: its
-- runs run as them. `owner_roles` are the roles their token held when they turned it
-- on, trusted until `authorized_until` (renewed by the owner), since roles come only
-- in a sign-in token. `config` is the trigger as the version it fires declares it.
-- `position` is a poll's saved place (Gmail's history ID, #242). Each firing is
-- recorded in trigger_firings, newest kept.

CREATE TABLE triggers (
    tenant_id        uuid        NOT NULL REFERENCES tenants (id),
    agent_id         text        NOT NULL,
    name             text        NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]{0,62}$'),
    kind             text        NOT NULL CHECK (kind IN ('schedule', 'gmail')),
    version          text        NOT NULL,
    config           jsonb       NOT NULL,
    owner_id         text        NOT NULL,
    owner_roles      text[]      NOT NULL,
    approver_roles   text[]      NOT NULL DEFAULT '{}',
    authorized_until timestamptz NOT NULL,
    state            text        NOT NULL DEFAULT 'on' CHECK (state IN ('on', 'paused')),
    paused_reason    text        CHECK (length(paused_reason) <= 500),
    failures         integer     NOT NULL DEFAULT 0 CHECK (failures >= 0),
    position         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, agent_id, name)
);
CREATE INDEX triggers_by_owner ON triggers (tenant_id, owner_id);

CREATE TABLE trigger_firings (
    tenant_id    uuid        NOT NULL REFERENCES tenants (id),
    agent_id     text        NOT NULL,
    name         text        NOT NULL,
    firing_key   text        NOT NULL CHECK (length(firing_key) BETWEEN 1 AND 300),
    scheduled_at timestamptz,
    outcome      text        NOT NULL CHECK (outcome IN ('started', 'succeeded', 'failed',
                                                        'refused', 'skipped')),
    reason       text        CHECK (length(reason) <= 500),
    run_id       text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, agent_id, name, firing_key)
);
CREATE INDEX trigger_firings_newest ON trigger_firings (tenant_id, agent_id, name, created_at DESC);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['triggers', 'trigger_firings'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = app_tenant()) '
            'WITH CHECK (tenant_id = app_tenant())', t);
        EXECUTE format('ALTER TABLE %I OWNER TO agent_builder_owner', t);
        EXECUTE format('GRANT SELECT ON %I TO agent_builder_readonly', t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO agent_builder_app', t);
    END LOOP;
END;
$$;

-- Runs a trigger started say so (ADR 0018 §2).
ALTER TABLE runs DROP CONSTRAINT runs_channel_check;
ALTER TABLE runs ADD CONSTRAINT runs_channel_check
    CHECK (channel IN ('rest', 'mcp', 'a2a', 'trigger'));
ALTER TABLE runs ADD COLUMN trigger_name text CHECK (length(trigger_name) <= 63);
