-- Dedicated worker pools (ADR 0017 §4, #223).
--
-- An operator may give a tenant a pool: the gateway then admits its runs to that pool's
-- task queue (<runs queue>.<pool>), which only the pool's own workers poll, so they
-- never run on shared workers, and wait while the pool is down. No pool: shared. The
-- name is a DNS label, as the chart names the pool's Deployment after it. Like the
-- rest of tenant_limits, operators set it and the app only reads it.
ALTER TABLE tenant_limits ADD COLUMN worker_pool text
    CHECK (worker_pool ~ '^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$');
