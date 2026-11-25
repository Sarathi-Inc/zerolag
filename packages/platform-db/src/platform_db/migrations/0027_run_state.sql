-- Runs read from the database (#239): a run's read model, saved as it changes.
--
-- `state` is the model encoded as the run's own Temporal payloads are (encrypted with
-- its tenant's key; offloaded to object storage if large), so this table never holds
-- it in clear. `state_seq` orders the saves: the gateway writes 1 at admission, the
-- workflow counts on from there, and a save never replaces a later one. Retention and
-- tenant deletion remove it with the row.
ALTER TABLE runs ADD COLUMN state bytea CHECK (octet_length(state) <= 262144);
ALTER TABLE runs ADD COLUMN state_seq bigint NOT NULL DEFAULT 0;
