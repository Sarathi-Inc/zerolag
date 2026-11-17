-- Tenant deletion (§12, §17, #82). A tenant being deleted is marked `deleting`,
-- which stops all tenant work (platform_db.Database.tenant refuses it), while
-- its data is removed from every store. It ends as a `deleted` tombstone with
-- its name scrubbed, so the ID is never reused and the deletion is auditable.

ALTER TABLE tenants DROP CONSTRAINT tenants_status_check;
ALTER TABLE tenants ADD CONSTRAINT tenants_status_check
    CHECK (status IN ('active', 'suspended', 'deleting', 'deleted'));
ALTER TABLE tenants ADD COLUMN deleted_at timestamptz;

-- Both act only on the tenant set in the transaction (RLS still applies: the
-- owner sees just that row), so they can't reach another tenant.
CREATE FUNCTION begin_tenant_deletion() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    AS $$
BEGIN
    UPDATE tenants SET status = 'deleting'
    WHERE id = app_tenant() AND status IN ('active', 'suspended', 'deleting');
    IF NOT FOUND AND NOT EXISTS (
        SELECT 1 FROM tenants WHERE id = app_tenant() AND status = 'deleted'
    ) THEN
        RAISE EXCEPTION 'no tenant to delete in this transaction';
    END IF;  -- already deleted: nothing to do
END
$$;

CREATE FUNCTION finish_tenant_deletion() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    AS $$
BEGIN
    UPDATE tenants SET status = 'deleted', name = '[deleted]', deleted_at = now()
    WHERE id = app_tenant() AND status IN ('deleting', 'deleted');
    IF NOT FOUND THEN
        RAISE EXCEPTION 'the tenant is not being deleted';
    END IF;
END
$$;

DO $$
BEGIN
    EXECUTE format('ALTER FUNCTION begin_tenant_deletion() SET search_path = %I, pg_temp',
                   current_schema());
    EXECUTE format('ALTER FUNCTION finish_tenant_deletion() SET search_path = %I, pg_temp',
                   current_schema());
END
$$;
ALTER FUNCTION begin_tenant_deletion() OWNER TO agent_builder_owner;
ALTER FUNCTION finish_tenant_deletion() OWNER TO agent_builder_owner;
REVOKE EXECUTE ON FUNCTION begin_tenant_deletion() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION finish_tenant_deletion() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION begin_tenant_deletion() TO agent_builder_app;
GRANT EXECUTE ON FUNCTION finish_tenant_deletion() TO agent_builder_app;
