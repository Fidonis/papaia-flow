-- The deputy of a workflow (OPS-24-A2, GV-18; ADR 0167): the person who is
-- responsible while the owner is away. A workflow that writes, sends or
-- deletes is submitted and released only while its owner and its deputy are
-- two different active persons. Written by flow-control only (command
-- set_deputy, an entry of the governance chain); flow-api reads it.
CREATE TABLE flow_api.workflow_deputies (
    workflow text PRIMARY KEY CHECK (workflow ~ '^[a-z][a-z0-9-]{0,62}$'),
    deputy text NOT NULL CHECK (deputy ~ '^[!-~]{1,255}$'),
    set_by text NOT NULL CHECK (length(set_by) BETWEEN 1 AND 255),
    set_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
