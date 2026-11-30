-- Access log per step (SE-61, M2 WP6, ADR 0046): who (pseudonym only),
-- workflow, digest, run identity, scope, decision, reason, size, duration and
-- the hash of the arguments; never payloads, arguments, prompts or mail
-- contents. Rows older than P-20 (90 days) are folded into daily counts.
CREATE TABLE flow_gov.access_log (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    person text NOT NULL DEFAULT '' CHECK (person = '' OR person ~ '^p-[0-9a-f]{24}$'),
    workflow text NOT NULL,
    digest text NOT NULL,
    run_id bigint NOT NULL,
    step_id text NOT NULL,
    attempt int NOT NULL,
    run_mode text NOT NULL,
    scope text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('allow', 'deny')),
    reason_code text NOT NULL DEFAULT '',
    outcome text NOT NULL DEFAULT '',
    size_bytes bigint,
    duration_ms bigint,
    argument_hash text NOT NULL CHECK (argument_hash ~ '^sha256:[0-9a-f]{64}$')
);
CREATE INDEX access_log_at ON flow_gov.access_log (at);

CREATE TABLE flow_gov.access_daily (
    day date NOT NULL,
    workflow text NOT NULL,
    scope text NOT NULL,
    decision text NOT NULL,
    outcome text NOT NULL,
    steps bigint NOT NULL,
    size_bytes bigint NOT NULL,
    PRIMARY KEY (day, workflow, scope, decision, outcome)
);
