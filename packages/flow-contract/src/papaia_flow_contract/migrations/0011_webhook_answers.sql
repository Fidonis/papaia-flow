-- Answers to the callers of webhooks (ADR 0121).
--
-- One row per accepted event whose subscription declares `answer` with
-- `mode: step`: either the answer a step of the run gave (`answered`), or
-- the mark that the run ended, or no run started, without one (`ended`;
-- the receiver then sends the fallback of the declaration). The key is the
-- key of deduplication, so the first row wins and a repeated delivery of the
-- same event gets the same answer while the row is kept. flow-control writes
-- and purges; flow-ingress only reads. The body is kept only until
-- `expires_at`; the audit keeps its digest, never the content.

CREATE TABLE flow_providers.answers (
    source text NOT NULL,
    event_id text NOT NULL,
    subscription text NOT NULL REFERENCES flow_providers.subscriptions (id),
    outcome text NOT NULL CHECK (outcome IN ('answered', 'ended')),
    run_id bigint,
    step text,
    status smallint,
    media_type text,
    headers jsonb NOT NULL DEFAULT '{}',
    body bytea,
    digest text,
    reason text,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (source, event_id),
    CHECK (outcome = 'ended' OR (status IS NOT NULL AND media_type IS NOT NULL
        AND body IS NOT NULL AND digest IS NOT NULL))
);
CREATE INDEX answers_expiry ON flow_providers.answers (expires_at);
