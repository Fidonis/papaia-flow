-- Access store (M2 WP2, ADR 0042): folders and bindings of part 3.3.
CREATE SCHEMA flow_access;

-- Folders form a tree of depth at most 4 below the root `/`.
CREATE TABLE flow_access.folders (
    path text PRIMARY KEY
        CHECK (path = '/' OR path ~ '^(/[a-z][a-z0-9-]{0,62}){1,4}$'),
    parent text REFERENCES flow_access.folders (path),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((path = '/') = (parent IS NULL))
);
INSERT INTO flow_access.folders (path, parent, created_by) VALUES ('/', NULL, 'system');

-- A binding links a group, person or service identity with a folder role in
-- one environment. Revoked bindings stay for the record; only active ones
-- count. The owner rules are checked by the store under a lock on the folder.
CREATE TABLE flow_access.bindings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('group', 'person', 'service')),
    subject text NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 255),
    folder text NOT NULL REFERENCES flow_access.folders (path),
    role text NOT NULL
        CHECK (role IN ('viewer', 'runner', 'editor', 'reviewer', 'support', 'owner')),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_by text,
    revoked_at timestamptz,
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE UNIQUE INDEX bindings_active
    ON flow_access.bindings (kind, subject, folder, role, environment)
    WHERE revoked_at IS NULL;
CREATE INDEX bindings_by_subject ON flow_access.bindings (kind, subject)
    WHERE revoked_at IS NULL;
CREATE INDEX bindings_by_folder ON flow_access.bindings (folder, environment)
    WHERE revoked_at IS NULL;
