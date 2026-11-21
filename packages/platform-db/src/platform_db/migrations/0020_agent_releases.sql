-- Agent releases: canaries and rollbacks (#37).
--
-- Which published versions an agent's new runs get: the stable one, and optionally a
-- canary for a share of them. An agent without a release runs its latest published
-- version, as before. A run is pinned to its version when it's admitted, so changing
-- the release never touches runs already in flight.

CREATE TABLE agent_releases (
    tenant_id       uuid        NOT NULL REFERENCES tenants (id),
    agent_id        text        NOT NULL,
    stable_version  text        NOT NULL,
    canary_version  text,
    canary_percent  integer     NOT NULL DEFAULT 0 CHECK (canary_percent BETWEEN 0 AND 100),
    updated_by      text        NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, agent_id),
    FOREIGN KEY (tenant_id, agent_id, stable_version) REFERENCES agents (tenant_id, agent_id, version),
    FOREIGN KEY (tenant_id, agent_id, canary_version) REFERENCES agents (tenant_id, agent_id, version),
    CHECK (canary_version IS NULL OR canary_version <> stable_version),
    CHECK ((canary_version IS NULL) = (canary_percent = 0))
);

ALTER TABLE agent_releases ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_releases FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON agent_releases USING (tenant_id = app_tenant())
    WITH CHECK (tenant_id = app_tenant());
ALTER TABLE agent_releases OWNER TO agent_builder_owner;
GRANT SELECT ON agent_releases TO agent_builder_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON agent_releases TO agent_builder_app;
