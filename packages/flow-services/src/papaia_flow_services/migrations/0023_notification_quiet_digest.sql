-- Quiet hours and the daily digest of notifications (FA-39; ADR 0119).
-- Additive: without a preference nothing changes.

ALTER TABLE flow_api.notification_preferences
    -- Outside the working time of the folder a message waits for the next
    -- working start; only a message the step calls urgent passes.
    ADD COLUMN quiet_hours boolean NOT NULL DEFAULT false,
    -- ``daily``: messages of urgency ``info`` are kept per channel and sent
    -- as one message at the next working start.
    ADD COLUMN digest text NOT NULL DEFAULT 'off' CHECK (digest IN ('off', 'daily'));

ALTER TABLE flow_api.notification_deliveries
    -- The delivery is kept for the digest of its person and channel.
    ADD COLUMN digest boolean NOT NULL DEFAULT false,
    -- The delivery whose one message carries this one, while it is leased.
    ADD COLUMN digest_lead bigint;
CREATE INDEX notification_deliveries_digest ON flow_api.notification_deliveries (digest_lead)
    WHERE digest_lead IS NOT NULL;
