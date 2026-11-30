-- Person directory for joiner, mover and leaver (SE-26, P-11, P-08; ADR 0061).
-- Written only by flow-control: the internal SCIM endpoint and the periodic
-- reconciliation with the IdP. flow-api reads it on every request, so a lock
-- takes effect on the next request, and marks tasks as done. A separate
-- schema keeps it out of the table grants flow-api holds on flow_access.
CREATE SCHEMA flow_directory;
REVOKE ALL ON SCHEMA flow_directory FROM PUBLIC;

CREATE TABLE flow_directory.persons (
    person_id text PRIMARY KEY CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    -- Resource id of the SCIM client or user id in the IdP.
    external_id text NOT NULL UNIQUE CHECK (octet_length(external_id) BETWEEN 1 AND 255),
    user_name text NOT NULL CHECK (octet_length(user_name) BETWEEN 1 AND 255),
    active boolean NOT NULL,
    -- Exactly one source of groups per installation (SE-26).
    source text NOT NULL CHECK (source IN ('scim', 'idp')),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    -- Set when the effects of a lock ran; cleared when the person is active again.
    locked_at timestamptz
);

CREATE TABLE flow_directory.groups (
    id text PRIMARY KEY CHECK (octet_length(id) BETWEEN 1 AND 255),
    display_name text NOT NULL UNIQUE CHECK (octet_length(display_name) BETWEEN 1 AND 255),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Group membership by group name, the subject of group bindings.
CREATE TABLE flow_directory.memberships (
    person_id text NOT NULL REFERENCES flow_directory.persons (person_id) ON DELETE CASCADE,
    group_name text NOT NULL CHECK (octet_length(group_name) BETWEEN 1 AND 255),
    PRIMARY KEY (person_id, group_name)
);

-- Follow-up tasks of a lock: hand over ownership, rotate a secret the person
-- knew (P-08: at once after a leaver with knowledge).
CREATE TABLE flow_directory.tasks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('hand_over_ownership', 'rotate_secret')),
    person_id text NOT NULL,
    object_kind text NOT NULL CHECK (object_kind IN ('folder', 'secret')),
    object_id text NOT NULL CHECK (octet_length(object_id) BETWEEN 1 AND 512),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    done_by text,
    done_at timestamptz,
    note text CHECK (octet_length(note) <= 1000),
    CHECK ((done_at IS NULL) = (done_by IS NULL))
);
CREATE UNIQUE INDEX tasks_open_once ON flow_directory.tasks (kind, person_id, object_kind, object_id)
    WHERE done_at IS NULL;
