-- Owner-scoped scheduled prompts executed by the Hermes-backed worker.
CREATE TABLE cron_jobs (
    id VARCHAR(36) PRIMARY KEY,
    owner_person_id VARCHAR(36) NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    name VARCHAR(128) NOT NULL,
    prompt TEXT NOT NULL,
    schedule VARCHAR(128) NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    next_run_at TIMESTAMP WITH TIME ZONE NOT NULL,
    last_run_at TIMESTAMP WITH TIME ZONE,
    last_status VARCHAR(32),
    last_error VARCHAR(500),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE INDEX ix_cron_jobs_owner_person_id ON cron_jobs (owner_person_id);
CREATE INDEX ix_cron_jobs_due ON cron_jobs (enabled, next_run_at);
