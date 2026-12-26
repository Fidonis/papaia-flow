-- A submitted version that waited too long is escalated (ADR 0059): the
-- persons who can decide the slot and the administrators are reminded
-- (issue 189), kind 'release_waiting', once per release and slot.
ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN (
            'step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held',
            'account_locked', 'unreachable', 'owner_delegation_missing', 'owner_reauth',
            'release', 'release_waiting'
        )
    );
