-- Remy initial schema. Applied by src.api.migrations.
CREATE TABLE people (
    id VARCHAR(36) PRIMARY KEY,
    subject_id VARCHAR(128) NOT NULL UNIQUE,
    trust_rank INTEGER NOT NULL CHECK (trust_rank IN (0, 1, 2)),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE person_external_identities (
    id VARCHAR(36) PRIMARY KEY,
    person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    connector VARCHAR(32) NOT NULL,
    external_id VARCHAR(128) NOT NULL,
    linked_by_person_id VARCHAR(36) REFERENCES people(id),
    linked_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT uq_person_external_identity UNIQUE (connector, external_id)
);

CREATE TABLE audit_events (
    id VARCHAR(36) PRIMARY KEY,
    actor_id VARCHAR(128) NOT NULL,
    action VARCHAR(128) NOT NULL,
    decision VARCHAR(32) NOT NULL,
    resource VARCHAR(256) NOT NULL,
    reason TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE trust_grants (
    id VARCHAR(36) PRIMARY KEY,
    person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    granted_by_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    capability VARCHAR(64) NOT NULL,
    resource_scope VARCHAR(256) NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    revoked_at TIMESTAMP WITH TIME ZONE,
    revoked_by_person_id VARCHAR(36) REFERENCES people(id),
    revocation_reason TEXT,
    created_audit_event_id VARCHAR(36) REFERENCES audit_events(id),
    revoked_audit_event_id VARCHAR(36) REFERENCES audit_events(id)
);

CREATE TABLE agent_profiles (
    id VARCHAR(36) PRIMARY KEY,
    owner_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    name VARCHAR(128) NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    lifecycle_state VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE conversations (
    id VARCHAR(36) PRIMARY KEY,
    owner_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE messages (
    id VARCHAR(36) PRIMARY KEY,
    conversation_id VARCHAR(36) NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    actor_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    role VARCHAR(32) NOT NULL,
    content TEXT NOT NULL,
    provenance VARCHAR(32) NOT NULL DEFAULT 'stated',
    source VARCHAR(64) NOT NULL DEFAULT 'chat',
    observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE INDEX ix_people_subject_id ON people (subject_id);
CREATE INDEX ix_person_external_identities_person_id ON person_external_identities (person_id);
CREATE INDEX ix_trust_grants_person_id ON trust_grants (person_id);
CREATE INDEX ix_trust_grants_capability ON trust_grants (capability);
CREATE INDEX ix_agent_profiles_owner_person_id ON agent_profiles (owner_person_id);
CREATE INDEX ix_conversations_owner_person_id ON conversations (owner_person_id);
CREATE INDEX ix_messages_conversation_id ON messages (conversation_id);
CREATE INDEX ix_messages_actor_person_id ON messages (actor_person_id);
CREATE INDEX ix_audit_events_actor_id ON audit_events (actor_id);
CREATE INDEX ix_audit_events_created_at ON audit_events (created_at);
