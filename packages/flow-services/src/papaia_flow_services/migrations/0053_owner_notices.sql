-- Notices of workflows that run as their owner (ADR 0214):
-- 'owner_delegation_missing' when a start finds no active delegation of the
-- owner (no run, run_id 0, one per workflow and day), 'owner_reauth' when a
-- run as the owner waits for a new delegation.
ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN (
            'step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held',
            'account_locked', 'unreachable', 'owner_delegation_missing', 'owner_reauth'
        )
    );
