-- Notices to the assistant (FL-26, ADR 0150).
--
-- kind 'closed': an approval task was decided; persons who were told about
-- it over a webhook channel get a notice that it is done (task.closed).
-- kind 'completed': the reply of a run started from a conversation
-- (run.completed), sent to the person who started it.
--
-- fallback_of / fallback_reason: a delivery made because the receiver of an
-- earlier one did not know the person (404). It names that delivery and the
-- reason, so the delivery log says why the next channel was used.

ALTER TABLE flow_api.notifications
    DROP CONSTRAINT notifications_kind_check,
    ADD CONSTRAINT notifications_kind_check CHECK (
        kind IN ('step', 'approval', 'reminder', 'added', 'unreached', 'closed', 'completed')
    );

ALTER TABLE flow_api.notification_deliveries
    ADD COLUMN fallback_of bigint REFERENCES flow_api.notification_deliveries (id)
        ON DELETE SET NULL,
    ADD COLUMN fallback_reason text CHECK (fallback_reason ~ '^[a-z][a-z0-9_]{0,39}$'),
    ADD CONSTRAINT notification_deliveries_fallback CHECK (
        (fallback_of IS NULL) = (fallback_reason IS NULL)
    );
