-- Releases with approval (M2 WP5, ADR 0048).
--
-- A release is the submitted deployment digest with its risk level (SE-13),
-- change class (SE-56), the approval slots it needs and the persons whose
-- work it is (SE-12). Rows are written by flow-control only; flow-api reads.
CREATE TABLE flow_api.releases (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workflow text NOT NULL,
    folder text NOT NULL,
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    definition text NOT NULL,
    definition_digest text NOT NULL,
    behaviour_digest text NOT NULL,
    deployment_digest text NOT NULL,
    lock jsonb NOT NULL,
    capabilities jsonb NOT NULL,
    diff jsonb,
    risk_level text NOT NULL CHECK (risk_level IN ('G', 'T', 'H', 'K')),
    risk_reasons jsonb NOT NULL,
    slots jsonb NOT NULL,
    change_class text NOT NULL CHECK (change_class IN ('new', 'behaviour', 'cosmetic')),
    author_ceiling jsonb NOT NULL,
    submitter text NOT NULL,
    authors jsonb NOT NULL,
    state text NOT NULL
        CHECK (state IN ('submitted', 'approved', 'rejected', 'withdrawn', 'active', 'superseded')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    decided_at timestamptz,
    activated_at timestamptz
);
CREATE INDEX releases_by_workflow ON flow_api.releases (workflow, id DESC);
CREATE INDEX releases_by_digest ON flow_api.releases (deployment_digest) WHERE state = 'approved';
-- At most one active release per workflow and environment.
CREATE UNIQUE INDEX releases_one_active ON flow_api.releases (workflow, environment)
    WHERE state = 'active';

-- Decisions on slots; the immutable evidence is flow_gov.approval_evidence.
CREATE TABLE flow_api.release_decisions (
    release_id bigint NOT NULL REFERENCES flow_api.releases (id),
    slot text NOT NULL CHECK (slot IN ('self', 'reviewer', 'data_owner', 'dpo', 'adopt')),
    person text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve', 'reject')),
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (release_id, slot),
    UNIQUE (release_id, person)
);
