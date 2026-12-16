-- Request correlation metadata and audit references for persistent approvals.
ALTER TABLE approvals ADD COLUMN request_id VARCHAR(64);
ALTER TABLE approvals ADD COLUMN conversation_id VARCHAR(36);
ALTER TABLE approvals ADD COLUMN created_audit_event_id VARCHAR(36) REFERENCES audit_events(id);
ALTER TABLE approvals ADD COLUMN decided_audit_event_id VARCHAR(36) REFERENCES audit_events(id);
ALTER TABLE approvals ADD COLUMN consumed_audit_event_id VARCHAR(36) REFERENCES audit_events(id);

CREATE INDEX ix_approvals_request_id ON approvals (request_id);
CREATE INDEX ix_approvals_conversation_id ON approvals (conversation_id);
