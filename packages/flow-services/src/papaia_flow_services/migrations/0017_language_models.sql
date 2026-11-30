-- Language-model steps: test-set runs of the release gate (ADR 0083) and the
-- usage the budgets are counted from (ADR 0084).
--
-- llm_evaluations: one test-set run for one evaluation key (environment,
-- workflow and the pins of every llm step in the lock file). flow-control
-- writes the request and the verdict; a worker claims the run and reports one
-- result per case: which check failed, never the answer of the model.
-- llm_usage: tokens and cost of every reported llm call, per run and per
-- workflow; no prompt, no answer.
CREATE TABLE flow_api.llm_evaluations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evaluation_key text NOT NULL CHECK (evaluation_key ~ '^sha256:[0-9a-f]{64}$'),
    environment text NOT NULL,
    workflow text NOT NULL,
    release_id bigint REFERENCES flow_api.releases (id),
    deployment_digest text NOT NULL CHECK (deployment_digest ~ '^sha256:[0-9a-f]{64}$'),
    pins jsonb NOT NULL,
    cases jsonb NOT NULL,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'passed', 'failed')),
    requested_by text NOT NULL,
    worker text,
    token_hash text,
    lease_until timestamptz,
    results jsonb,
    tokens bigint,
    standin boolean,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    CHECK ((state IN ('passed', 'failed')) = (finished_at IS NOT NULL))
);
CREATE INDEX llm_evaluations_key ON flow_api.llm_evaluations (evaluation_key, id);
CREATE INDEX llm_evaluations_open ON flow_api.llm_evaluations (id)
    WHERE state IN ('queued', 'running');

CREATE TABLE flow_api.llm_usage (
    run_id bigint NOT NULL,
    workflow text NOT NULL,
    environment text NOT NULL,
    step text NOT NULL,
    tokens integer NOT NULL CHECK (tokens >= 0),
    cost numeric CHECK (cost >= 0),
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX llm_usage_run ON flow_api.llm_usage (run_id);
CREATE INDEX llm_usage_period ON flow_api.llm_usage (workflow, environment, at);
