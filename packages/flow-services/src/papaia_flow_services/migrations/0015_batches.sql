-- Batch over rows in runs of their own (FA-33, GW-16, ADR 0078).
--
-- batches: one row per batch step of a parent run, written together with all
-- its chunks in one transaction, so a repeated start finds the batch and
-- never loads the rows twice.
-- batch_chunks: the rows of a chunk until its run starts (then they live in
-- that run only), and the run of the chunk. flow-control starts a chunk run
-- with the engine's start key 'batch:<batch>:<chunk>', so a start repeated
-- after a crash finds the run started before.
-- batch_errors: the error list; one row at most per row of the batch.
CREATE TABLE flow_api.batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL,
    step text NOT NULL CHECK (octet_length(step) BETWEEN 1 AND 1000),
    workflow text NOT NULL,
    folder text NOT NULL,
    deployment_digest text NOT NULL CHECK (deployment_digest ~ '^sha256:[0-9a-f]{64}$'),
    run_mode text NOT NULL,
    started_by text NOT NULL DEFAULT '',
    pointer text NOT NULL,
    path text NOT NULL,
    frame jsonb NOT NULL,
    size integer NOT NULL CHECK (size BETWEEN 1 AND 5000),
    parallel integer NOT NULL CHECK (parallel BETWEEN 1 AND 32),
    max_errors integer CHECK (max_errors >= 0),
    total integer NOT NULL CHECK (total BETWEEN 0 AND 1000000),
    processed integer NOT NULL DEFAULT 0,
    failed integer NOT NULL DEFAULT 0,
    skipped integer NOT NULL DEFAULT 0,
    state text NOT NULL DEFAULT 'running'
        CHECK (state IN ('running', 'stopping', 'succeeded', 'failed', 'cancelled')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    delivered_at timestamptz,
    UNIQUE (run_id, step)
);
CREATE INDEX batches_open ON flow_api.batches (id) WHERE delivered_at IS NULL;

CREATE TABLE flow_api.batch_chunks (
    batch_id bigint NOT NULL REFERENCES flow_api.batches (id) ON DELETE CASCADE,
    n integer NOT NULL CHECK (n >= 0),
    first_row integer NOT NULL CHECK (first_row >= 0),
    count integer NOT NULL CHECK (count BETWEEN 1 AND 5000),
    rows jsonb,
    child_run bigint UNIQUE,
    state text NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'started', 'done', 'failed', 'skipped')),
    PRIMARY KEY (batch_id, n),
    CHECK ((state = 'pending') = (rows IS NOT NULL)),
    CHECK (state IN ('pending', 'skipped') OR child_run IS NOT NULL)
);
CREATE INDEX batch_chunks_open ON flow_api.batch_chunks (batch_id, n)
    WHERE state IN ('pending', 'started');

CREATE TABLE flow_api.batch_errors (
    batch_id bigint NOT NULL REFERENCES flow_api.batches (id) ON DELETE CASCADE,
    row_no integer NOT NULL CHECK (row_no >= 0),
    step text NOT NULL,
    error jsonb NOT NULL,
    child_run bigint NOT NULL,
    PRIMARY KEY (batch_id, row_no)
);
