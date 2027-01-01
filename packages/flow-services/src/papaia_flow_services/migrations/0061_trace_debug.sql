-- Debug of the traces of one workflow (ADR 0241), written by flow-control: a
-- person asks with a reason, somebody releases it, it ends. At most one per
-- workflow has not ended. The persons are kept to tell a self-approval and to
-- show who decided; erasing one empties the column.
CREATE TABLE flow_api.trace_debug (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workflow text NOT NULL CHECK (workflow ~ '^[a-z][a-z0-9-]{0,62}$'),
    -- NULL: forgotten, 90 days after the end or with the person.
    reason text CHECK (char_length(reason) BETWEEN 1 AND 500),
    requested_by text,
    -- Who made the person who asked the deputy of the workflow, kept from the
    -- request on; NULL: they asked as owner or administrator.
    appointed_by text,
    requested_at timestamptz NOT NULL,
    -- The clock of the database, as the designations have it: only one from
    -- before the request makes an independent second person.
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    approved_by text,
    -- The clock of the database, as runs have it: only runs created after it count.
    approved_at timestamptz,
    -- The version that was active then. The release goes on with later ones.
    approved_version text,
    self_approved boolean NOT NULL DEFAULT false,
    -- Set once with the release and never moved.
    expires_at timestamptz,
    ended_at timestamptz,
    ended text CHECK (ended IN
        ('declined', 'lapsed', 'hand', 'expired', 'four_eyes', 'unreadable', 'off',
         'restore')),
    ended_by text,
    CHECK ((approved_at IS NULL) = (expires_at IS NULL)),
    CHECK ((ended_at IS NULL) = (ended IS NULL))
);

CREATE UNIQUE INDEX trace_debug_one_open ON flow_api.trace_debug (workflow) WHERE ended_at IS NULL;
CREATE INDEX trace_debug_workflow ON flow_api.trace_debug (workflow, id);

-- Who put the deputy in, once somebody else named the same person again: set_by
-- and set_at say who did so last. NULL: nobody did, set_by is who put them in.
ALTER TABLE flow_api.workflow_deputies ADD COLUMN appointed_by text;
