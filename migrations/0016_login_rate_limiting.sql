-- Login rate limiting: track failed authentication attempts per identifier.
CREATE TABLE login_attempts (
    id VARCHAR(36) PRIMARY KEY,
    identifier VARCHAR(256) NOT NULL,
    success BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE INDEX ix_login_attempts_identifier_created ON login_attempts (identifier, created_at);
