-- Structured, scoped conversation artifacts.
CREATE TABLE artifacts (
    id VARCHAR(36) PRIMARY KEY,
    owner_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    conversation_id VARCHAR(36) NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    source_message_id VARCHAR(36) REFERENCES messages(id) ON DELETE SET NULL,
    artifact_type VARCHAR(16) NOT NULL
        CHECK (artifact_type IN ('chart', 'table', 'image', 'code', 'file', 'text', 'markdown')),
    title VARCHAR(200) NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    provenance VARCHAR(64) NOT NULL DEFAULT 'chat',
    status VARCHAR(16) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'ready', 'failed')),
    error_code VARCHAR(64),
    error_message VARCHAR(500),
    provider VARCHAR(64),
    model VARCHAR(128),
    storage_ref VARCHAR(500),
    alt_text VARCHAR(500),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE
);

CREATE INDEX ix_artifacts_owner_person_id ON artifacts (owner_person_id);
CREATE INDEX ix_artifacts_conversation_id ON artifacts (conversation_id);
CREATE INDEX ix_artifacts_conversation_deleted ON artifacts (conversation_id, deleted_at);
CREATE INDEX ix_artifacts_source_message_id ON artifacts (source_message_id);
CREATE INDEX ix_artifacts_created_at ON artifacts (created_at);
