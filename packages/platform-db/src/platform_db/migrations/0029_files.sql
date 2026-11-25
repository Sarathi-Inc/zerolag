-- Files in runs (ADR 0019, #244).
--
-- A file is a row here and its bytes, encrypted, at tenants/<tenant>/files/<id>/data in
-- object storage. Runs carry only references. `state`: scanning until ClamAV says it's
-- clean (then usable) or not (refused: its bytes are gone, `reason` says why). An upload
-- belongs to whoever uploaded it; a file a run's step made, to that run.
CREATE TABLE files (
    tenant_id    uuid        NOT NULL REFERENCES tenants (id),
    id           text        NOT NULL CHECK (id ~ '^fil_[0-9a-f]{32}$'),
    name         text        NOT NULL CHECK (length(name) BETWEEN 1 AND 255),
    media_type   text        NOT NULL CHECK (length(media_type) BETWEEN 3 AND 127),
    size         bigint      NOT NULL CHECK (size >= 0),
    sha256       text        NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    origin       text        NOT NULL CHECK (origin IN ('upload', 'connector', 'render')),
    owner_id     text,       -- an upload's principal
    run_id       text,       -- a run's file: the run whose step made it
    state        text        NOT NULL DEFAULT 'scanning'
                             CHECK (state IN ('scanning', 'clean', 'refused')),
    reason       text        CHECK (length(reason) <= 500),
    expires_at   timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    CHECK ((origin = 'upload') = (owner_id IS NOT NULL)),
    CHECK ((origin = 'upload') OR run_id IS NOT NULL)
);
CREATE INDEX files_by_owner ON files (tenant_id, owner_id, created_at DESC);
CREATE INDEX files_by_run ON files (tenant_id, run_id);
CREATE INDEX files_expiring ON files (expires_at) WHERE expires_at IS NOT NULL;

ALTER TABLE files ENABLE ROW LEVEL SECURITY;
ALTER TABLE files FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON files USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());
ALTER TABLE files OWNER TO agent_builder_owner;
GRANT SELECT ON files TO agent_builder_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON files TO agent_builder_app;
