-- Which provider an execution was handed to (AR-62, ADR 0080).
--
-- An execution id is "<run>:<step>:<attempt>" and can be guessed. flow-control
-- records here, at the claim, the provider it hands the step to; flow-ingress
-- binds an upload to an execution only for that provider and only until the
-- step's deadline. Without this any registered provider could bind artifacts
-- to another run, for example pages that a batch of that run reads.

CREATE TABLE flow_providers.executions (
    execution text PRIMARY KEY,
    provider text NOT NULL REFERENCES flow_providers.providers (name),
    expires_at timestamptz NOT NULL
);

CREATE INDEX executions_expiry ON flow_providers.executions (expires_at);
