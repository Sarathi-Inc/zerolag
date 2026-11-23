-- An agent's emit step is a webhook event, agent.emit (#200): webhooks may take it.

ALTER TABLE webhooks DROP CONSTRAINT webhooks_events_check;
ALTER TABLE webhooks ADD CONSTRAINT webhooks_events_check
    CHECK (cardinality(events) > 0 AND events <@ ARRAY[
        'run.finished', 'run.waiting_for_approval', 'run.needs_reconciliation',
        'agent.emit']::text[]);
