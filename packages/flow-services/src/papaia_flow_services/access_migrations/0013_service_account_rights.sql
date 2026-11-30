-- Rights on the service accounts of workflows (FL-14; FLO-27-A4, FLO-27-A5;
-- ADR 0152). ``use``: a person, an IdP group or a service identity may name
-- the account in ``run_as`` of a draft or a release. ``assign``: a named
-- person approves a release that names the account; the slot
-- ``service_account`` is theirs. Revoked rights stay as history.
CREATE TABLE flow_access.service_account_rights (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account text NOT NULL CHECK (account ~ '^svc-flow-[a-z][a-z0-9-]{0,53}$'),
    "right" text NOT NULL CHECK ("right" IN ('use', 'assign')),
    kind text NOT NULL CHECK (kind IN ('group', 'person', 'service')),
    subject text NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 255),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_by text,
    revoked_at timestamptz,
    CHECK ("right" = 'use' OR kind = 'person'),
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE UNIQUE INDEX service_account_rights_active ON flow_access.service_account_rights
    (account, "right", kind, subject, environment) WHERE revoked_at IS NULL;
CREATE INDEX service_account_rights_by_subject ON flow_access.service_account_rights
    (kind, subject) WHERE revoked_at IS NULL;
