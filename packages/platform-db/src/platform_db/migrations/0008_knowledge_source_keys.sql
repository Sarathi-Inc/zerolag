-- Stable, readable keys for knowledge sources (#81), so a spec can name its
-- sources (`knowledge.sources: [{source_id: employee-handbook}]`) without
-- embedding a tenant's database IDs. Optional, unique within the tenant.
ALTER TABLE knowledge_sources
    ADD COLUMN key text CHECK (key ~ '^[a-z0-9][a-z0-9_-]{0,99}$');
CREATE UNIQUE INDEX knowledge_sources_key ON knowledge_sources (tenant_id, key)
    WHERE key IS NOT NULL;
