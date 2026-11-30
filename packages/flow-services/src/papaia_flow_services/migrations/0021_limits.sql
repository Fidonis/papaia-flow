-- Rate limits of the API and quotas of run starts (ADR 0117).
--
-- rate_buckets: one token bucket per person and per service identity,
-- charged by flow-api with one statement per call.
CREATE TABLE flow_api.rate_buckets (
    subject text PRIMARY KEY CHECK (octet_length(subject) BETWEEN 1 AND 300),
    tokens double precision NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- run_quotas: limits of run starts for a workflow ('workflow:<name>') or a
-- folder with its subfolders ('folder:/<path>'), written by flow-control.
CREATE TABLE flow_api.run_quotas (
    scope text PRIMARY KEY CHECK (scope ~ '^(workflow:.+|folder:/.*)$'
        AND octet_length(scope) <= 600),
    runs_per_hour integer CHECK (runs_per_hour >= 1),
    runs_per_day integer CHECK (runs_per_day >= 1),
    concurrent_per_starter integer CHECK (concurrent_per_starter >= 1),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (num_nonnulls(runs_per_hour, runs_per_day, concurrent_per_starter) >= 1)
);
