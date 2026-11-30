-- Evidence of approval tasks in runs (SE-57, ADR 0077). A task decision has
-- the slot 'task:<step>', the named outcome of the step as decision, and the
-- release of the run's deployment if there is one (a draft run in dev has
-- none). The immutability trigger of 0006 is unchanged.
ALTER TABLE flow_gov.approval_evidence ALTER COLUMN release_id DROP NOT NULL;
ALTER TABLE flow_gov.approval_evidence DROP CONSTRAINT approval_evidence_decision_check;
ALTER TABLE flow_gov.approval_evidence ADD CONSTRAINT approval_evidence_decision_check
    CHECK (
        decision IN ('approve', 'reject', 'self', 'adopt')
        OR (slot LIKE 'task:%' AND decision ~ '^[a-z][a-z0-9_-]{0,62}$')
    );
ALTER TABLE flow_gov.approval_evidence ADD CONSTRAINT approval_evidence_release_or_task
    CHECK (release_id IS NOT NULL OR slot LIKE 'task:%');
