-- Uncertain charges (ADR 0011 §4, #128): a hold whose outcome is unknown stays
-- pending at its full amount until it's reconciled, never zero (#32). These record
-- when it became pending (for the settlement window), and who resolved it and how.

ALTER TABLE reservations
    ADD COLUMN pending_since timestamptz,
    ADD COLUMN resolved_by   text CHECK (length(resolved_by) <= 200),
    ADD COLUMN resolution    text CHECK (length(resolution) <= 500);
CREATE INDEX reservations_pending ON reservations (tenant_id, pending_since) WHERE status = 'pending';
