-- Person runs after a restore (FL-43, FLO-50-A1 and SA-11 in the wording of
-- Ä-22; ISB-P05).
--
-- Delegations from a restore point are invalid. The step post-restore halts
-- every unfinished person run with error class identity_revoked, like a
-- revocation, and marks it with identity_hold = 'restore'. Unlike a
-- revocation (identity_hold NULL), such a run is released again once the
-- person grants a new delegation: it can then be decided and ends. A
-- revocation after the restore makes the hold permanent again.

ALTER TABLE flow_exec.runs
    ADD COLUMN identity_hold text,
    ADD CONSTRAINT runs_identity_hold CHECK (
        identity_hold IS NULL OR (identity_hold = 'restore' AND identity_revoked_at IS NOT NULL)
    );

-- flow-control looks for such runs every round (a release the grant could
-- not make); there are few, and only unfinished ones matter.
CREATE INDEX runs_restore_hold ON flow_exec.runs (subject)
    WHERE identity_hold = 'restore' AND finished_at IS NULL;
