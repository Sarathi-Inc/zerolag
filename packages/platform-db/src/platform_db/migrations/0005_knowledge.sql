-- Knowledge sources and their ingestion (technical guide §12, ADR 0008, #78).
-- Originals live in object storage under a tenant prefix; these tables hold
-- metadata, access lists, pipeline status and chunks. Vectors arrive with
-- index generations (#79).

CREATE TABLE knowledge_sources (
    tenant_id          uuid        NOT NULL REFERENCES tenants (id),
    id                 uuid        NOT NULL DEFAULT uuidv7(),
    name               text        NOT NULL CHECK (length(name) BETWEEN 1 AND 300),
    -- Who may retrieve it: principal IDs, or '*' for everyone in the tenant.
    allowed_principals text[]      NOT NULL DEFAULT '{}',
    created_by         text        NOT NULL,
    -- The version retrieval uses. It changes only when a newer version is ready,
    -- so a failed or half-finished ingestion is never visible.
    active_version     integer,
    status             text        NOT NULL DEFAULT 'active'
                                   CHECK (status IN ('active', 'deleting', 'deleted')),
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE knowledge_versions (
    tenant_id        uuid        NOT NULL,
    source_id        uuid        NOT NULL,
    version          integer     NOT NULL CHECK (version > 0),
    object_key       text        NOT NULL,
    sha256           text        NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes       bigint      NOT NULL CHECK (size_bytes >= 0),
    media_type       text,
    filename         text,
    pipeline_version text        NOT NULL,
    status           text        NOT NULL DEFAULT 'queued' CHECK (status IN (
                         'queued', 'scanning', 'parsing', 'chunking', 'embedding',
                         'indexing', 'ready', 'failed', 'deleting', 'deleted')),
    error            jsonb,
    quarantined      boolean     NOT NULL DEFAULT false,  -- malware: kept for review only
    chunk_count      integer,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    ready_at         timestamptz,
    PRIMARY KEY (tenant_id, source_id, version),
    FOREIGN KEY (tenant_id, source_id) REFERENCES knowledge_sources (tenant_id, id)
);
-- Ingestion work that needs attention, or is still running.
CREATE INDEX knowledge_versions_status
    ON knowledge_versions (tenant_id, status) WHERE status NOT IN ('ready', 'deleted');

CREATE TABLE knowledge_chunks (
    tenant_id    uuid    NOT NULL,
    source_id    uuid    NOT NULL,
    version      integer NOT NULL,
    chunk_index  integer NOT NULL CHECK (chunk_index >= 0),
    text         text    NOT NULL,
    heading_path text[]  NOT NULL DEFAULT '{}',  -- the headings the chunk sits under
    page         integer,
    token_count  integer NOT NULL,
    PRIMARY KEY (tenant_id, source_id, version, chunk_index),
    FOREIGN KEY (tenant_id, source_id, version)
        REFERENCES knowledge_versions (tenant_id, source_id, version)
);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['knowledge_sources', 'knowledge_versions', 'knowledge_chunks']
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
