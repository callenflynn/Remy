-- Singleton setup-state row used to make first-run setup atomic across databases.
-- A single row (id = 'single') is locked with SELECT FOR UPDATE before any
-- setup mutation, guaranteeing that only one request can complete setup.
CREATE TABLE setup_state (
    id VARCHAR(36) PRIMARY KEY DEFAULT 'single',
    setup_completed BOOLEAN NOT NULL DEFAULT FALSE,
    setup_completed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Ensure exactly one row exists.
INSERT INTO setup_state (id, setup_completed) VALUES ('single', FALSE)
ON CONFLICT (id) DO NOTHING;

-- Unique constraint guarantees a single row (defense in depth for the PK default).
CREATE UNIQUE INDEX uq_setup_state_single ON setup_state (id);
