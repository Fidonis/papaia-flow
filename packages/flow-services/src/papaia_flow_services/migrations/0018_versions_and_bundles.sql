-- Human versions, signed bundles, import and clone (ADR 0114).

-- A version `major.minor` belongs to one definition digest of a workflow for
-- good. flow-control assigns it when the digest becomes active for the first
-- time; activating the digest again (rollback) shows the same number.
CREATE TABLE flow_api.workflow_versions (
    workflow text NOT NULL,
    major int NOT NULL CHECK (major >= 1),
    minor int NOT NULL CHECK (minor >= 0),
    definition_digest text NOT NULL CHECK (definition_digest ~ '^sha256:[0-9a-f]{64}$'),
    bump text NOT NULL CHECK (bump IN ('first', 'major', 'minor')),
    reasons jsonb NOT NULL DEFAULT '[]',
    change_note text NOT NULL DEFAULT ''
        CHECK (char_length(change_note) <= 200 AND change_note !~ '[[:cntrl:]]'),
    changes jsonb NOT NULL DEFAULT '[]',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (workflow, major, minor),
    UNIQUE (workflow, definition_digest)
);

CREATE FUNCTION flow_api.refuse_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'a row of % is immutable', TG_TABLE_NAME;
END $$;
CREATE TRIGGER workflow_versions_immutable BEFORE UPDATE OR DELETE
    ON flow_api.workflow_versions
    FOR EACH ROW EXECUTE FUNCTION flow_api.refuse_change();

-- What is active when this migration runs is version 1.0 of its workflow;
-- deployments superseded before have no number.
INSERT INTO flow_api.workflow_versions (workflow, major, minor, definition_digest, bump)
    SELECT workflow, 1, 0, definition_digest, 'first' FROM flow_api.deployments
    WHERE state = 'active';

-- A label is a movable name for one version of a workflow.
CREATE TABLE flow_api.workflow_labels (
    workflow text NOT NULL,
    label text NOT NULL CHECK (label ~ '^[a-z][a-z0-9_-]{0,31}$'),
    major int NOT NULL,
    minor int NOT NULL,
    moved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (workflow, label),
    FOREIGN KEY (workflow, major, minor) REFERENCES flow_api.workflow_versions
);

-- The change note of a release becomes the note of the version it activates.
ALTER TABLE flow_api.releases ADD COLUMN change_note text NOT NULL DEFAULT '';
-- A release built from a draft that came from a bundle without a trusted
-- signature says so to everyone who decides on it.
ALTER TABLE flow_api.releases ADD COLUMN untrusted_origin boolean NOT NULL DEFAULT false;

-- Bundles name the installation they come from by this id, never by a host.
ALTER TABLE flow_api.installation ADD COLUMN id uuid NOT NULL DEFAULT gen_random_uuid();

-- Public halves of the keys this installation signs its bundles with; old
-- ones stay, so its own earlier bundles keep verifying after a rotation.
CREATE TABLE flow_api.export_keys (
    key_id text PRIMARY KEY CHECK (key_id ~ '^ed25519:[0-9a-f]{16}$'),
    public_key text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Trust store: keys of other publishers whose bundles are imported as
-- trusted. Proposed by one person, accepted by another (as providers,
-- ADR 0050). Written by flow-control only.
CREATE TABLE flow_api.bundle_publishers (
    key_id text PRIMARY KEY CHECK (key_id ~ '^ed25519:[0-9a-f]{16}$'),
    public_key text NOT NULL,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
    state text NOT NULL CHECK (state IN ('proposed', 'accepted', 'rejected')),
    proposed_by text NOT NULL,
    proposed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    approved_by text,
    decided_at timestamptz,
    reason text NOT NULL DEFAULT ''
);

-- One row per imported bundle: a second import of the same bundle returns
-- the result of the first.
CREATE TABLE flow_api.imports (
    bundle_digest text PRIMARY KEY CHECK (bundle_digest ~ '^sha256:[0-9a-f]{64}$'),
    workflow text NOT NULL,
    signer text,
    untrusted boolean NOT NULL,
    imported_by text NOT NULL,
    result jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Where a draft came from: a bundle (import) or another workflow (clone).
-- The row is written with the draft and never changed.
CREATE TABLE flow_api.deployment_origins (
    deployment_id bigint PRIMARY KEY REFERENCES flow_api.deployments (id),
    workflow text NOT NULL,
    definition_digest text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('import', 'clone')),
    bundle_digest text NOT NULL,
    signer text,
    untrusted boolean NOT NULL,
    imported_by text NOT NULL,
    derived_from jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX deployment_origins_by_definition
    ON flow_api.deployment_origins (workflow, definition_digest);
CREATE TRIGGER deployment_origins_immutable BEFORE UPDATE OR DELETE
    ON flow_api.deployment_origins
    FOR EACH ROW EXECUTE FUNCTION flow_api.refuse_change();
