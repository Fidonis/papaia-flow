-- Internal target of a notification channel (ADR 0120).
--
-- A channel of kind 'webhook' may send its signed events to one address
-- inside the installation: scheme, host, port and path in one spelling. The
-- address reaches notification_channels only through the approval of a
-- second person who named exactly it; NULL: the address of the connection.
ALTER TABLE flow_api.notification_channels
    ADD COLUMN internal_target text
        CHECK (internal_target IS NULL
               OR (kind = 'webhook' AND NOT external
                   AND internal_target ~ '^https?://[a-z0-9.-]+:[0-9]{1,5}/'
                   AND octet_length(internal_target) <= 500));

ALTER TABLE flow_api.notification_channel_proposals
    ADD COLUMN internal_target text
        CHECK (internal_target IS NULL
               OR (kind = 'webhook' AND NOT external
                   AND internal_target ~ '^https?://[a-z0-9.-]+:[0-9]{1,5}/'
                   AND octet_length(internal_target) <= 500));
