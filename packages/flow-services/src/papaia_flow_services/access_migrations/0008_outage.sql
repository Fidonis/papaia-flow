-- Host command for an IdP outage (SE-27, ADR 0065): it can pause and lock,
-- nothing else. A lock acts on the next request at once; pause and the
-- effects of a lock are applied by flow-control in its next round.
CREATE TABLE flow_directory.host_actions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('pause', 'lock')),
    person_id text CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    actor text NOT NULL CHECK (octet_length(actor) BETWEEN 1 AND 255),
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 1000),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    applied_at timestamptz,
    lifted_by text,
    lifted_at timestamptz,
    CHECK ((kind = 'lock') = (person_id IS NOT NULL)),
    CHECK ((lifted_at IS NULL) = (lifted_by IS NULL)),
    CHECK (kind = 'lock' OR lifted_at IS NULL)
);
CREATE INDEX host_locks ON flow_directory.host_actions (person_id)
    WHERE kind = 'lock' AND lifted_at IS NULL;
