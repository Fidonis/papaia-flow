-- Worker pools, concurrency limits and compensation marks (WP8, ADR 0033).
--
-- queue.pool: the worker pool that may execute the step (OP-13). A worker of
--   one pool never receives a step of another pool (B-16).
-- queue.limit_keys: the keys the step counts against while it is leased:
--   provider:<name>, connection:<name>, model:<name> (GW-19).
-- runs.comp_*: fenced lease of the compensation call in progress; one holder
--   at a time.
-- compensation_marks: attempt mark of a compensation call, written directly
--   before the call; outcome once the worker reports (AR-13, AR-17).

ALTER TABLE flow_exec.queue
    ADD COLUMN pool text NOT NULL DEFAULT 'default' CHECK (pool ~ '^[a-z][a-z0-9-]{0,31}$'),
    ADD COLUMN limit_keys text[] NOT NULL DEFAULT '{}';
CREATE INDEX queue_limit_keys ON flow_exec.queue USING gin (limit_keys) WHERE state = 'leased';
CREATE INDEX queue_worker ON flow_exec.queue (worker) WHERE state = 'leased';

ALTER TABLE flow_exec.runs
    ADD COLUMN comp_fence bigint,
    ADD COLUMN comp_worker text,
    ADD COLUMN comp_lease_until timestamptz,
    ADD COLUMN comp_marked boolean NOT NULL DEFAULT false;

CREATE TABLE flow_exec.compensation_marks (
    run_id   bigint NOT NULL,
    path     text NOT NULL,
    attempt  int NOT NULL CHECK (attempt >= 1),
    fence    bigint NOT NULL,
    worker   text NOT NULL,
    at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome  text CHECK (outcome IN ('ok', 'failed')),
    PRIMARY KEY (run_id, fence)
);
CREATE INDEX compensation_marks_path ON flow_exec.compensation_marks (run_id, path);
