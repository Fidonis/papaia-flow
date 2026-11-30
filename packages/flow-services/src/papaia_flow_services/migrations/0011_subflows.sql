-- Subflow runs (AR-11, ADR 0064): one child run per subflow step of a
-- parent run. The row is written before the child starts, so a repeated
-- start never starts a second child; the end of the child is delivered to
-- the waiting parent once.
CREATE TABLE flow_api.subflows (
    parent_run bigint NOT NULL,
    step text NOT NULL CHECK (octet_length(step) BETWEEN 1 AND 1000),
    child_run bigint UNIQUE,
    deployment_digest text NOT NULL CHECK (deployment_digest ~ '^sha256:[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    delivered_at timestamptz,
    PRIMARY KEY (parent_run, step)
);
CREATE INDEX subflows_undelivered ON flow_api.subflows (child_run) WHERE delivered_at IS NULL;
