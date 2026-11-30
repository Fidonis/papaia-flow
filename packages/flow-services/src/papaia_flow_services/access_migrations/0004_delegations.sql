-- Delegations (SE-28, P-14; ADR 0058): one active delegation per delegator,
-- to exactly one other person, for a folder, at most 90 days. ``roles`` is
-- the snapshot of the delegator's delegable realm roles when they made it
-- themselves; NULL when flow-admin named the deputy of a designation.
CREATE TABLE flow_access.delegations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    delegator text NOT NULL CHECK (octet_length(delegator) BETWEEN 1 AND 255),
    delegate text NOT NULL CHECK (octet_length(delegate) BETWEEN 1 AND 255),
    folder text NOT NULL REFERENCES flow_access.folders (path),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    roles text[],
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 1000),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    until timestamptz NOT NULL,
    ended_by text,
    ended_at timestamptz,
    CHECK (delegate <> delegator),
    CHECK (until > created_at AND until <= created_at + interval '90 days'),
    CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX delegations_one_per_delegator ON flow_access.delegations
    (delegator, environment) WHERE ended_at IS NULL;
CREATE INDEX delegations_by_delegate ON flow_access.delegations (delegate) WHERE ended_at IS NULL;

-- Hand-over of a 'caller' run in needs_reauth to another person (SE-08,
-- G4-14). The latest row names the person who may continue the run with
-- their own token and rights.
CREATE TABLE flow_access.run_handovers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL,
    from_person text NOT NULL,
    to_person text NOT NULL CHECK (octet_length(to_person) BETWEEN 1 AND 255),
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 1000),
    handed_by text NOT NULL,
    deputy_for text,
    handed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (to_person <> from_person)
);
CREATE INDEX run_handovers_by_run ON flow_access.run_handovers (run_id, id);
