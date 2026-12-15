-- Correction, soft-deletion, and archive state for memory provenance.
ALTER TABLE messages ADD COLUMN edited_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE messages ADD COLUMN deleted_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE messages ADD COLUMN archived_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_messages_deleted_at ON messages (deleted_at);
CREATE INDEX ix_messages_archived_at ON messages (archived_at);
