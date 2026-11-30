-- Approval tasks of runs, escalation stages and operating calendars
-- (FA-07, FA-37, SE-18, SE-48, SE-57; ADR 0077). Written by flow-control only.

-- Calendar per folder; the installation default covers every other folder.
CREATE TABLE flow_api.calendars (
    folder text PRIMARY KEY CHECK (octet_length(folder) BETWEEN 1 AND 500),
    spec jsonb NOT NULL,
    version integer NOT NULL DEFAULT 1,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- One task per wait of a run at an approval step. A new wait (a retried run
-- reaching the step again) is a new task (T-26).
CREATE TABLE flow_api.approval_tasks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    step text NOT NULL CHECK (octet_length(step) BETWEEN 1 AND 1000),
    workflow text NOT NULL,
    folder text NOT NULL,
    deployment_digest text NOT NULL,
    started_by text NOT NULL,
    parameter_hash text NOT NULL CHECK (parameter_hash ~ '^sha256:[0-9a-f]{64}$'),
    persons text[] NOT NULL,
    groups text[] NOT NULL,
    outcomes text[] NOT NULL CHECK (cardinality(outcomes) >= 1),
    quorum integer NOT NULL CHECK (quorum >= 1),
    title text,
    since timestamptz NOT NULL,
    due_at timestamptz,
    state text NOT NULL DEFAULT 'open'
        CHECK (state IN ('open', 'decided', 'cancelled', 'closed')),
    decision text,
    decided_at timestamptz,
    delivered_at timestamptz,
    reminded_at timestamptz,
    UNIQUE (run_id, position, since),
    CHECK ((state IN ('decided', 'cancelled')) = (decided_at IS NOT NULL))
);
CREATE INDEX approval_tasks_live ON flow_api.approval_tasks (run_id)
    WHERE state = 'open' OR (state = 'decided' AND delivered_at IS NULL);

-- One vote per person and task. The form is run data: it is kept only until
-- the decision reaches the run, then removed.
CREATE TABLE flow_api.approval_votes (
    task_id bigint NOT NULL REFERENCES flow_api.approval_tasks (id) ON DELETE CASCADE,
    person text NOT NULL,
    deputy text,
    outcome text NOT NULL,
    form jsonb,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (task_id, person)
);

-- Escalation stages of a task, due in working time of the folder (FA-37).
CREATE TABLE flow_api.approval_stages (
    task_id bigint NOT NULL REFERENCES flow_api.approval_tasks (id) ON DELETE CASCADE,
    stage integer NOT NULL CHECK (stage >= 0),
    due_at timestamptz NOT NULL,
    action jsonb NOT NULL,
    fired_at timestamptz,
    PRIMARY KEY (task_id, stage)
);
CREATE INDEX approval_stages_due ON flow_api.approval_stages (due_at) WHERE fired_at IS NULL;
