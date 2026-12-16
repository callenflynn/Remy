-- Durable, scoped SQL memory records with provenance and lifecycle state.
CREATE TABLE memory_records (
    id VARCHAR(36) PRIMARY KEY,
    owner_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    conversation_id VARCHAR(36) NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    source_message_id VARCHAR(36) REFERENCES messages(id) ON DELETE SET NULL,
    source_reference VARCHAR(256),
    created_by_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    updated_by_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    content TEXT NOT NULL,
    structured_value_json TEXT,
    memory_type VARCHAR(32) NOT NULL DEFAULT 'note'
        CHECK (memory_type IN ('fact', 'preference', 'event', 'note', 'summary')),
    importance INTEGER NOT NULL DEFAULT 1 CHECK (importance BETWEEN 0 AND 3),
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    provenance VARCHAR(32) NOT NULL DEFAULT 'stated'
        CHECK (provenance IN ('stated', 'inferred', 'imported')),
    claim_status VARCHAR(16) NOT NULL DEFAULT 'stated'
        CHECK (claim_status IN ('stated', 'inferred', 'disputed')),
    review_state VARCHAR(16) NOT NULL DEFAULT 'proposed'
        CHECK (review_state IN ('proposed', 'committed')),
    state VARCHAR(16) NOT NULL DEFAULT 'active'
        CHECK (state IN ('active', 'archived', 'deleted')),
    observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE,
    deleted_at TIMESTAMP WITH TIME ZONE,
    corrected_at TIMESTAMP WITH TIME ZONE,
    correction_reference VARCHAR(128),
    reviewed_at TIMESTAMP WITH TIME ZONE,
    dispute_reason TEXT
);

CREATE INDEX ix_memory_records_owner_person_id ON memory_records (owner_person_id);
CREATE INDEX ix_memory_records_conversation_id ON memory_records (conversation_id);
CREATE INDEX ix_memory_records_source_message_id ON memory_records (source_message_id);
CREATE INDEX ix_memory_records_state ON memory_records (state);
CREATE INDEX ix_memory_records_review_state ON memory_records (conversation_id, review_state);
CREATE INDEX ix_memory_records_created_at ON memory_records (created_at);
CREATE INDEX ix_memory_records_observed_at ON memory_records (observed_at);
