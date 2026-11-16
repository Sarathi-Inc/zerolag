-- Keyword search over knowledge chunks (ADR 0008 §5, #80), merged with vector
-- search at query time. English stemming for now; the configuration can move
-- per tenant or per source when multilingual retrieval needs it.
ALTER TABLE knowledge_chunks
    ADD COLUMN search tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
CREATE INDEX knowledge_chunks_search ON knowledge_chunks USING gin (search);
