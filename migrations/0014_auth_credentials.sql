-- Per-person login credentials and opaque server-side sessions.
CREATE TABLE person_credentials (
    person_id VARCHAR(36) PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    username VARCHAR(128) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    password_changed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE person_sessions (
    id VARCHAR(36) PRIMARY KEY,
    person_id VARCHAR(36) NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    revoked_at TIMESTAMP WITH TIME ZONE
);

CREATE INDEX ix_person_credentials_username ON person_credentials (username);
CREATE INDEX ix_person_sessions_person_id ON person_sessions (person_id);
CREATE INDEX ix_person_sessions_token_hash ON person_sessions (token_hash);
CREATE INDEX ix_person_sessions_expires_at ON person_sessions (expires_at);
