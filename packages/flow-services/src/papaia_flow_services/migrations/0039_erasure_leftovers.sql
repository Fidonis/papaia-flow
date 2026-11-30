-- One-time tasks of the erasure (PLT-66; ADR 0097): a name once its task
-- completed. 'leftovers': the events and artifacts of runs erased before
-- they were released with the run were purged by the retention sweep.
-- Written by flow-control only; names and times, no content.
CREATE TABLE flow_api.erasure_tasks (
    name text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_-]{0,62}$'),
    done_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A parked line of a revocation names the delegation, not the person
-- (PLT-66-A3): the person's HMAC is computed from the delegation when the
-- line is written.
ALTER TABLE flow_api.erasure_parked DROP COLUMN sub;
