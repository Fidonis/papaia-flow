-- Revocation of the identity of a person run (FL-15, FL-17, D-09; PLT-17,
-- PLT-58, FLO-29-A4).
--
-- identity_revoked_at is set once when the person a run acts as is locked,
-- deleted or stopped, or when the run's delegation is revoked. Such a run
-- halts with error class identity_revoked and nothing releases it again: no
-- kill switch, no approval, no lifted restriction and no re-authentication.
-- A reactivated person grants a new delegation and starts a new run.

ALTER TABLE flow_exec.runs
    ADD COLUMN identity_revoked_at timestamptz,
    ADD CONSTRAINT runs_revoked_person CHECK (
        identity_revoked_at IS NULL OR identity_kind = 'person'
    );

CREATE INDEX runs_person_unfinished ON flow_exec.runs (subject)
    WHERE identity_kind = 'person' AND finished_at IS NULL;
