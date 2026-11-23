-- Where a run was started from (ADR 0015 §7, #191): the REST API (and the builder UI,
-- which uses it), or MCP; A2A comes with phase 12. Runs before this came through REST.

ALTER TABLE runs
    ADD COLUMN channel text NOT NULL DEFAULT 'rest' CHECK (channel IN ('rest', 'mcp', 'a2a'));
