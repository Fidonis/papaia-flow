-- A restored version (FLO-07-A3, ADR 0170): the restore of an earlier
-- version is a new number bound to the digest of that version. Written by
-- flow-control with the release that brings the content back; the rows stay
-- immutable like every version.

-- The number a restore reserves and where its content comes from. A
-- version that was never restored keeps both empty.
ALTER TABLE flow_api.workflow_versions
    ADD COLUMN restored_major int,
    ADD COLUMN restored_minor int,
    ADD COLUMN release_id bigint REFERENCES flow_api.releases (id),
    ADD CONSTRAINT workflow_versions_restored_check CHECK (
        (restored_major IS NULL AND restored_minor IS NULL AND release_id IS NULL)
        OR (restored_major >= 1 AND restored_minor >= 0 AND release_id IS NOT NULL)
    );

-- A digest has one first number and any number of restored ones.
ALTER TABLE flow_api.workflow_versions
    DROP CONSTRAINT workflow_versions_workflow_definition_digest_key;
CREATE UNIQUE INDEX workflow_versions_first_of_digest
    ON flow_api.workflow_versions (workflow, definition_digest)
    WHERE restored_major IS NULL;
CREATE UNIQUE INDEX workflow_versions_of_release
    ON flow_api.workflow_versions (release_id) WHERE release_id IS NOT NULL;

-- The number a deployment was activated under, stored with it: a restore
-- of the same content never renames an earlier deployment or its runs, and
-- a number reserved by a restore names a deployment only once an activation
-- gave it (ADR 0170). Empty for drafts; before this migration a digest had
-- one number, which every activated deployment of it carries.
ALTER TABLE flow_api.deployments
    ADD COLUMN version_major int,
    ADD COLUMN version_minor int,
    ADD CONSTRAINT deployments_version_check CHECK (
        (version_major IS NULL AND version_minor IS NULL)
        OR (version_major >= 1 AND version_minor >= 0)
    );
UPDATE flow_api.deployments d
    SET version_major = v.major, version_minor = v.minor
    FROM flow_api.workflow_versions v
    WHERE v.workflow = d.workflow AND v.definition_digest = d.definition_digest
        AND d.state <> 'draft';
