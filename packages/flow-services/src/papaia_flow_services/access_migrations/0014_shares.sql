-- Shares of the library (FL-03, FLO-03; ADR 0156). A share gives a person or
-- an IdP group the level run, edit or review on one workflow or on a folder
-- and every folder below it, in one environment, optionally until a point in
-- time. It adds reach only, never a realm role. Revoked shares stay as
-- history; ended ones grant nothing.
CREATE TABLE flow_access.shares (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    folder text REFERENCES flow_access.folders (path),
    workflow text CHECK (workflow ~ '^[a-z][a-z0-9-]{0,62}$'),
    kind text NOT NULL CHECK (kind IN ('group', 'person')),
    subject text NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 255),
    level text NOT NULL CHECK (level IN ('run', 'edit', 'review')),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    until timestamptz,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_by text,
    revoked_at timestamptz,
    CHECK ((folder IS NULL) <> (workflow IS NULL)),
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE INDEX shares_by_subject ON flow_access.shares (kind, subject)
    WHERE revoked_at IS NULL;
CREATE INDEX shares_by_workflow ON flow_access.shares (workflow)
    WHERE revoked_at IS NULL AND workflow IS NOT NULL;
CREATE INDEX shares_by_folder ON flow_access.shares (folder)
    WHERE revoked_at IS NULL AND folder IS NOT NULL;
