-- Memory record metadata and review state for the memory agent boundary.
-- Messages remain the memory records; these columns let the memory agent
-- distinguish proposals from committed memories and support bounded pruning.
ALTER TABLE messages ADD COLUMN memory_type VARCHAR(32) NOT NULL DEFAULT 'note'
    CHECK (memory_type IN ('fact', 'preference', 'event', 'note', 'summary'));
ALTER TABLE messages ADD COLUMN importance INTEGER NOT NULL DEFAULT 1
    CHECK (importance BETWEEN 0 AND 3);
ALTER TABLE messages ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0
    CHECK (confidence >= 0.0 AND confidence <= 1.0);
ALTER TABLE messages ADD COLUMN review_state VARCHAR(16) NOT NULL DEFAULT 'committed'
    CHECK (review_state IN ('proposed', 'committed'));
ALTER TABLE messages ADD COLUMN retention_review_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_messages_review_state ON messages (conversation_id, review_state);
CREATE INDEX ix_messages_retention_review_at ON messages (retention_review_at);
