-- Rate-limit counters shared across all API worker processes.
-- Each (identifier, window_start) row holds an atomic failure count.
-- Upserts use ON CONFLICT ... DO UPDATE ... RETURNING so that concurrent
-- requests from different processes cannot both slip under the limit.
CREATE TABLE rate_limit_counters (
    identifier VARCHAR(256) NOT NULL,
    window_start TIMESTAMP WITH TIME ZONE NOT NULL,
    failure_count INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (identifier, window_start)
);

CREATE INDEX ix_rate_limit_counters_window ON rate_limit_counters (window_start);
