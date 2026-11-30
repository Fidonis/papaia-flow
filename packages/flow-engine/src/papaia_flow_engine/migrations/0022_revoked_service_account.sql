-- Revocation of the identity of a service run (FLO-28-A5, FL-17; ADR 0169).
--
-- A run of a service account the identity provider no longer accepts (locked,
-- disabled or deleted) halts at the step that asked for the account's token,
-- with error class identity_revoked, like the run of a revoked person: nothing
-- releases it again and it never acts as another identity. The restore mark
-- stays a matter of person runs: a restore ends delegations, not accounts.

ALTER TABLE flow_exec.runs
    DROP CONSTRAINT runs_revoked_person,
    ADD CONSTRAINT runs_revoked_identity CHECK (
        identity_revoked_at IS NULL OR identity_kind IN ('person', 'service')
    ),
    ADD CONSTRAINT runs_restore_hold_person CHECK (
        identity_hold IS NULL OR identity_kind = 'person'
    );
