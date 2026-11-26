-- When a trigger last checked, and what it found (#277). A Gmail poll that finds no new
-- mail records no firing, so without this a quiet trigger shows no sign it's working.
ALTER TABLE triggers
    ADD COLUMN last_checked_at timestamptz,
    ADD COLUMN last_check      text CHECK (length(last_check) <= 300);
