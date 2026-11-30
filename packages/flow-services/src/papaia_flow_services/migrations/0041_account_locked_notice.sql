-- Notice of a locked service account (FLO-28-A5; ADR 0169).
--
-- kind 'account_locked': the identity provider no longer accepts the service
-- account of a run; the run halts at its first step and the persons who may
-- assign the account and the submitter of the release are told once per run,
-- with a built-in text that carries no value of the run.

ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN (
            'step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held',
            'account_locked'
        )
    );
