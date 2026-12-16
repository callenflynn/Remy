-- Explicit share scope and optional expiry for conversation shares.
ALTER TABLE conversation_shares ADD COLUMN scope VARCHAR(32) NOT NULL DEFAULT 'conversation'
    CHECK (scope IN ('conversation'));
ALTER TABLE conversation_shares ADD COLUMN expires_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_conversation_shares_expires_at ON conversation_shares (expires_at);
