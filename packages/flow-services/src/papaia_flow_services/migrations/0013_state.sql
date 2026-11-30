-- State between runs and lookup tables (FA-34, GW-08, ADR 0076).
--
-- state_entries: one value per workflow and key, written by flow-control at
-- the claim of a state.set step (compare-and-set). The idempotency key of the
-- last write answers a repeated attempt without a second effect.
CREATE TABLE flow_api.state_entries (
    workflow text NOT NULL CHECK (octet_length(workflow) BETWEEN 1 AND 200),
    key text NOT NULL CHECK (octet_length(key) BETWEEN 1 AND 200),
    value jsonb NOT NULL,
    size integer NOT NULL CHECK (size BETWEEN 0 AND 65536),
    version bigint NOT NULL DEFAULT 1,
    last_key text NOT NULL,
    last_run bigint NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (workflow, key)
);

-- lookup_tables: read-only for runs; a version takes effect only after a
-- second person approved it (four eyes, like connections).
CREATE TABLE flow_api.lookup_tables (
    folder text NOT NULL CHECK (octet_length(folder) BETWEEN 1 AND 500),
    name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]{0,63}$'),
    version integer NOT NULL CHECK (version >= 1),
    value jsonb NOT NULL,
    size integer NOT NULL CHECK (size BETWEEN 0 AND 65536),
    state text NOT NULL DEFAULT 'proposed'
        CHECK (state IN ('proposed', 'approved', 'rejected', 'superseded')),
    proposed_by text NOT NULL,
    proposed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    decided_by text,
    decided_at timestamptz,
    reason text,
    PRIMARY KEY (folder, name, version),
    CHECK ((state = 'proposed') = (decided_by IS NULL)),
    CHECK (decided_by IS NULL OR decided_by <> proposed_by)
);
CREATE UNIQUE INDEX lookup_tables_one_approved
    ON flow_api.lookup_tables (folder, name) WHERE state = 'approved';
CREATE UNIQUE INDEX lookup_tables_one_proposed
    ON flow_api.lookup_tables (folder, name) WHERE state = 'proposed';
