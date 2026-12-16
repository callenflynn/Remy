-- Conversation rename, archive, and soft-delete lifecycle.
ALTER TABLE conversations ADD COLUMN archived_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE conversations ADD COLUMN deleted_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_conversations_archived_at ON conversations (archived_at);
CREATE INDEX ix_conversations_deleted_at ON conversations (deleted_at);
