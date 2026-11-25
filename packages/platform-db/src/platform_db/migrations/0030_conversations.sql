-- Chat agents' conversations (ADR 0020 §3-4, #250).
--
-- A conversation belongs to the person (or API key) that started it, with one agent
-- version. Each message is one run. Its text is stored encrypted (`sealed`: a data key
-- per message, wrapped by the transit key, bound to tenant, conversation and sequence),
-- so neither this table nor a backup of it holds a transcript in the clear. `run_id` on
-- the conversation is the run answering now: while it's set, another message waits.
CREATE TABLE conversations (
    tenant_id       uuid        NOT NULL REFERENCES tenants (id),
    id              text        NOT NULL CHECK (id ~ '^cnv_[0-9a-f]{32}$'),
    agent_id        text        NOT NULL,
    agent_version   text        NOT NULL,
    owner_id        text        NOT NULL,
    channel         text        NOT NULL CHECK (channel IN ('ui', 'api', 'a2a', 'mcp')),
    context_id      text        CHECK (length(context_id) BETWEEN 1 AND 200), -- A2A's
    run_id          text,       -- the run answering now, if any
    messages        integer     NOT NULL DEFAULT 0 CHECK (messages >= 0),
    characters      bigint      NOT NULL DEFAULT 0 CHECK (characters >= 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    last_message_at timestamptz,
    expires_at      timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id)
);
-- An A2A caller's context ID names one conversation of theirs with that agent.
CREATE UNIQUE INDEX conversations_by_context
    ON conversations (tenant_id, owner_id, agent_id, context_id) WHERE context_id IS NOT NULL;
CREATE INDEX conversations_by_owner ON conversations (tenant_id, owner_id, created_at DESC);
CREATE INDEX conversations_expiring ON conversations (expires_at);

CREATE TABLE conversation_messages (
    tenant_id       uuid        NOT NULL,
    conversation_id text        NOT NULL,
    seq             integer     NOT NULL CHECK (seq >= 1),
    role            text        NOT NULL CHECK (role IN ('user', 'agent')),
    sealed          bytea       NOT NULL, -- the text, encrypted
    characters      integer     NOT NULL CHECK (characters >= 0),
    run_id          text,       -- the run it started (user) or that wrote it (agent)
    state           text        NOT NULL DEFAULT 'answered'
                                CHECK (state IN ('answered', 'pending', 'unanswered')),
    at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, conversation_id, seq),
    FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id)
        ON DELETE CASCADE
);

-- How long a tenant keeps conversations after their last message (ADR 0020 §4).
ALTER TABLE tenant_limits ADD COLUMN conversation_retention_days integer
    CHECK (conversation_retention_days BETWEEN 1 AND 365);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['conversations', 'conversation_messages'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = app_tenant())
                        WITH CHECK (tenant_id = app_tenant())', t);
        EXECUTE format('ALTER TABLE %I OWNER TO agent_builder_owner', t);
        EXECUTE format('GRANT SELECT ON %I TO agent_builder_readonly', t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO agent_builder_app', t);
    END LOOP;
END $$;
