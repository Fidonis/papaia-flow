-- Approval evidence (SE-57, M2 WP5, ADR 0048): one immutable row per
-- decision on a release: who, when, digest, parameter hash, decision and
-- business key; no content. Kept apart from run data, so deleting runs
-- leaves it in place (T-60). Written by flow-control only.
CREATE TABLE flow_gov.approval_evidence (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    business_key text NOT NULL,
    release_id bigint NOT NULL,
    workflow text NOT NULL,
    folder text NOT NULL,
    environment text NOT NULL,
    slot text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve', 'reject', 'self', 'adopt')),
    person text NOT NULL,
    deployment_digest text NOT NULL,
    parameter_hash text NOT NULL,
    risk_level text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX approval_evidence_by_key ON flow_gov.approval_evidence (business_key);
CREATE INDEX approval_evidence_by_release ON flow_gov.approval_evidence (release_id);
CREATE FUNCTION flow_gov.evidence_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'approval evidence is immutable' USING ERRCODE = 'FX006';
END
$$;
CREATE TRIGGER approval_evidence_append_only BEFORE UPDATE OR DELETE
    ON flow_gov.approval_evidence FOR EACH ROW EXECUTE FUNCTION flow_gov.evidence_immutable();
CREATE TRIGGER approval_evidence_no_truncate BEFORE TRUNCATE
    ON flow_gov.approval_evidence FOR EACH STATEMENT EXECUTE FUNCTION flow_gov.evidence_immutable();
