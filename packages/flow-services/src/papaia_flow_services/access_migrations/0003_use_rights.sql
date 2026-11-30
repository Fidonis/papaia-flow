-- Rights of use per connection (SE-24, SE-14; ADR 0052): a person, an IdP
-- group or a service identity may declare the connection in a release
-- without raising its risk level (author ceiling). Revoked rights stay as
-- history.
CREATE TABLE flow_access.use_rights (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    connection text NOT NULL CHECK (connection ~ '^[a-z][a-z0-9-]{0,62}$'),
    kind text NOT NULL CHECK (kind IN ('group', 'person', 'service')),
    subject text NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 255),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_by text,
    revoked_at timestamptz,
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE UNIQUE INDEX use_rights_active ON flow_access.use_rights
    (connection, kind, subject, environment) WHERE revoked_at IS NULL;
