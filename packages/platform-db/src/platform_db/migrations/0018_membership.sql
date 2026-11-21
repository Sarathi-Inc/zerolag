-- Membership (ADR 0012 §5, #141, acceptance #26).
--
-- A principal an owner or admin has removed from the tenant. It can't sign in to this
-- tenant, a key that acts as it stops working, and its runs stop at their next
-- authorisation recheck. Reinstating it clears the mark.

ALTER TABLE principals
    ADD COLUMN removed_at timestamptz,
    ADD COLUMN removed_by text CHECK (length(removed_by) <= 200);
