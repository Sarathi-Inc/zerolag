-- The principal a connector operation was made for, from the run's trusted
-- context (#76). Nullable: operations recorded before this have none.
ALTER TABLE connector_operations ADD COLUMN principal_id text;
