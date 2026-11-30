-- Person, group and role as three kinds of assignee of an approval (FL-16,
-- FLO-30; addendum to ADR 0077).
--
-- ``roles`` names roles of the installation, matched by their exact name; a
-- role is never a group. Tasks stored before keep their ``groups`` list as it
-- is: nothing moves from one kind to the other.
ALTER TABLE flow_api.approval_tasks
    ADD COLUMN roles text[] NOT NULL DEFAULT '{}',
    -- Set while no active person of the directory can decide the task any
    -- more (all persons of its role or group removed or locked later); the
    -- run view names it and the persons responsible are told once.
    ADD COLUMN unreachable_at timestamptz;

-- How the person who voted was an assignee: by name, through a group or
-- through a role. NULL for votes recorded before.
ALTER TABLE flow_api.approval_votes
    ADD COLUMN assigned_as text CHECK (assigned_as IN ('person', 'group', 'role'));

-- kind 'unreachable': the notice of a waiting approval nobody can decide.
ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN (
            'step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed', 'held',
            'account_locked', 'unreachable'
        )
    );
