-- Record approval expiry once so expired approvals are audited and cannot be reused.
ALTER TABLE approvals ADD COLUMN expired_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_approvals_expired_at ON approvals (expired_at);
