-- Recalling memories by meaning (#220): one vector per memory and embedding model.
--
-- `content_sha256` is the text that was embedded. A correction changes the memory's
-- text, so its vector no longer matches and is ignored until it's embedded again (at
-- the next recall). A new model has no rows yet, and fills in the same way: no
-- rebuild. Recall filters a person's memories first (principal, agent, categories,
-- active, unexpired), then ranks that small set exactly: no approximate index.

CREATE TABLE memory_embeddings (
    tenant_id      uuid        NOT NULL,
    memory_id      uuid        NOT NULL,
    model          text        NOT NULL CHECK (length(model) BETWEEN 1 AND 200),
    dimensions     integer     NOT NULL CHECK (dimensions BETWEEN 1 AND 4096),
    content_sha256 text        NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    embedding      vector      NOT NULL CHECK (vector_dims(embedding) = dimensions),
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, memory_id, model),
    FOREIGN KEY (tenant_id, memory_id) REFERENCES memories (tenant_id, id) ON DELETE CASCADE
);

ALTER TABLE memory_embeddings ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_embeddings FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON memory_embeddings
    USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
ALTER TABLE memory_embeddings OWNER TO agent_builder_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON memory_embeddings TO agent_builder_app;
GRANT SELECT ON memory_embeddings TO agent_builder_readonly;
