-- Who can release debug of a workflow is told that a request waits (ADR 0246),
-- kind 'trace_debug', once per request.
ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN (
            'step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held',
            'account_locked', 'unreachable', 'owner_delegation_missing', 'owner_reauth',
            'release', 'release_waiting', 'trace_debug'
        )
    );
