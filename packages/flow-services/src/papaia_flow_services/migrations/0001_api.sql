-- Schema of the API (WP9, ADR 0039): deployments and idempotency keys.
CREATE SCHEMA flow_api;

-- A deployment is one applied definition with its lock file. Only `active`
-- deployments run; a draft stays a draft until someone with the right applies
-- it (FA-20: the build surface creates drafts only).
CREATE TABLE flow_api.deployments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workflow text NOT NULL,
    folder text NOT NULL,
    state text NOT NULL CHECK (state IN ('draft', 'active', 'superseded')),
    definition text NOT NULL CHECK (octet_length(definition) <= 1048576),
    definition_digest text NOT NULL CHECK (definition_digest ~ '^sha256:[0-9a-f]{64}$'),
    deployment_digest text CHECK (deployment_digest ~ '^sha256:[0-9a-f]{64}$'),
    lock jsonb,
    capabilities jsonb NOT NULL DEFAULT '[]',
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX deployments_one_active ON flow_api.deployments (workflow)
    WHERE state = 'active';
CREATE INDEX deployments_by_workflow ON flow_api.deployments (workflow, id DESC);

-- FA-19: a repeated Idempotency-Key has no second effect. The first request
-- inserts the key as pending; its answer is stored; a repetition with the same
-- fingerprint gets the stored answer, a different fingerprint is rejected.
CREATE TABLE flow_api.idempotency (
    principal text NOT NULL,
    key text NOT NULL CHECK (octet_length(key) BETWEEN 1 AND 255),
    fingerprint text NOT NULL,
    status int,
    body jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (principal, key)
);
CREATE INDEX idempotency_age ON flow_api.idempotency (created_at);
