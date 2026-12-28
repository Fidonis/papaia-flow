-- A submitted version tells the persons who can decide it (issue 189):
-- kind 'release', no run (run_id 0), one per release. ``release_id`` is
-- where the notice leads.
ALTER TABLE flow_api.notifications
    ADD COLUMN release_id bigint,
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN (
            'step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held',
            'account_locked', 'unreachable', 'owner_delegation_missing', 'owner_reauth',
            'release'
        )
    );
