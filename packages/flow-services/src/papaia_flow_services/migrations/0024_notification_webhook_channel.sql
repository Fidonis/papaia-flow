-- Channel kind ``webhook`` (FA-39; ADR 0119): a notification leaves as a
-- signed event through the provider ``http`` over the channel's connection.
ALTER TABLE flow_api.notification_channels
    DROP CONSTRAINT notification_channels_kind_check,
    ADD CONSTRAINT notification_channels_kind_check CHECK (kind IN ('mail', 'webhook'));
