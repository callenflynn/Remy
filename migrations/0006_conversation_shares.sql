-- Explicit, revocable conversation-sharing grants to another person.
CREATE TABLE conversation_shares (
    id VARCHAR(36) PRIMARY KEY,
    conversation_id VARCHAR(36) NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    shared_with_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    access_level VARCHAR(16) NOT NULL DEFAULT 'read' CHECK (access_level IN ('read', 'write')),
    created_by_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    reason TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    revoked_at TIMESTAMP WITH TIME ZONE,
    revoked_by_person_id VARCHAR(36) REFERENCES people(id),
    revocation_reason TEXT,
    created_audit_event_id VARCHAR(36) REFERENCES audit_events(id),
    revoked_audit_event_id VARCHAR(36) REFERENCES audit_events(id)
);

CREATE UNIQUE INDEX uq_conversation_shares_active
    ON conversation_shares (conversation_id, shared_with_person_id)
    WHERE revoked_at IS NULL;
CREATE INDEX ix_conversation_shares_shared_with
    ON conversation_shares (shared_with_person_id);
