-- An A2A task's contextId (ADR 0016 §4, #206): the client's own, kept with the run and
-- returned with the task. Null for runs that didn't come with one.

ALTER TABLE runs ADD COLUMN context_id text CHECK (length(context_id) BETWEEN 1 AND 200);
