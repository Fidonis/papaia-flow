-- Notice of a held run (FL-41, FLO-31-A1; ADR 0157).
--
-- kind 'held': a run is held after the retries of its step; the person who
-- started it and the submitter of its release are told once per hold, with
-- a built-in text that carries no value of the run.

ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN ('step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held')
    );
