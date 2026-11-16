-- Embeddings and index generations (ADR 0008 §4, #79).

-- pgvector lives in its own schema, which every connection puts after its own
-- (platform_db.runner.search_path). Creating an extension needs elevated
-- rights: where the migration role lacks them, an operator creates it first.
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector SCHEMA extensions;
GRANT USAGE ON SCHEMA extensions
    TO agent_builder_owner, agent_builder_app, agent_builder_readonly;

-- A generation is one way of embedding a tenant's knowledge: a model (with its
-- dimensions) applied to chunks from one chunker version. A new generation is
-- built beside the active one, then switched to in one step. The old one is
-- kept, retired, so switching back is just as quick.
CREATE TABLE index_generations (
    tenant_id       uuid        NOT NULL REFERENCES tenants (id),
    id              uuid        NOT NULL DEFAULT uuidv7(),
    model           text        NOT NULL,
    -- Each size needs its own vector index below: adding one is a migration.
    dimensions      integer     NOT NULL CHECK (dimensions IN (768, 1024)),
    chunker_version text        NOT NULL,
    status          text        NOT NULL DEFAULT 'building'
                                CHECK (status IN ('building', 'active', 'retired')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    activated_at    timestamptz,
    retired_at      timestamptz,
    PRIMARY KEY (tenant_id, id)
);
CREATE UNIQUE INDEX index_generations_one_active
    ON index_generations (tenant_id) WHERE status = 'active';

CREATE TABLE knowledge_embeddings (
    tenant_id     uuid    NOT NULL,
    generation_id uuid    NOT NULL,
    source_id     uuid    NOT NULL,
    version       integer NOT NULL,
    chunk_index   integer NOT NULL,
    dimensions    integer NOT NULL,
    embedding     vector  NOT NULL CHECK (vector_dims(embedding) = dimensions),
    PRIMARY KEY (tenant_id, generation_id, source_id, version, chunk_index),
    FOREIGN KEY (tenant_id, generation_id) REFERENCES index_generations (tenant_id, id),
    FOREIGN KEY (tenant_id, source_id, version, chunk_index)
        REFERENCES knowledge_chunks (tenant_id, source_id, version, chunk_index)
        ON DELETE CASCADE
);
-- Approximate nearest-neighbour indexes, one per vector size (cosine distance).
-- Queries cast to the size and filter on it, so the planner can use them.
CREATE INDEX knowledge_embeddings_hnsw_768 ON knowledge_embeddings
    USING hnsw ((embedding::vector(768)) vector_cosine_ops) WHERE dimensions = 768;
CREATE INDEX knowledge_embeddings_hnsw_1024 ON knowledge_embeddings
    USING hnsw ((embedding::vector(1024)) vector_cosine_ops) WHERE dimensions = 1024;

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['index_generations', 'knowledge_embeddings']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I'
            ' USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())', t
        );
        EXECUTE format('ALTER TABLE %I OWNER TO agent_builder_owner', t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO agent_builder_app', t);
        EXECUTE format('GRANT SELECT ON %I TO agent_builder_readonly', t);
    END LOOP;
END
$$;
