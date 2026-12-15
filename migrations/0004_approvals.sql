-- Persistent approval requests for consequential approval-gated actions.
CREATE TABLE approvals (
    id VARCHAR(36) PRIMARY KEY,
    requested_by_person_id VARCHAR(36) NOT NULL REFERENCES people(id),
    action VARCHAR(128) NOT NULL,
    resource VARCHAR(256) NOT NULL,
    parameters_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'denied')),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    decided_at TIMESTAMP WITH TIME ZONE,
    decided_by_person_id VARCHAR(36) REFERENCES people(id),
    decision_reason TEXT,
    consumed_at TIMESTAMP WITH TIME ZONE
);

CREATE INDEX ix_approvals_requested_by_person_id ON approvals (requested_by_person_id);
CREATE INDEX ix_approvals_status ON approvals (status);
CREATE INDEX ix_approvals_action_resource ON approvals (action, resource);
