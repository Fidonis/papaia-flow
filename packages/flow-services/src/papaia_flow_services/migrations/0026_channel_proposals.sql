-- Channels of notifications over the API (ADR 0118).
--
-- A channel that leaves the installation, or whose ceiling is above
-- 'internal', is written here first and reaches notification_channels only
-- after a second person approved it. One open proposal per channel; a new
-- one replaces it.
CREATE TABLE flow_api.notification_channel_proposals (
    name text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_-]{0,62}$' AND name <> 'tasklist'),
    kind text NOT NULL CHECK (kind IN ('mail', 'webhook')),
    connection text NOT NULL CHECK (connection ~ '^[a-z][a-z0-9-]{0,62}$'),
    max_data_class text NOT NULL,
    external boolean NOT NULL,
    proposed_by text NOT NULL CHECK (octet_length(proposed_by) BETWEEN 1 AND 255),
    proposed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Who approved the channel in force; NULL for a channel that needed no
-- second person or was set by the installation.
ALTER TABLE flow_api.notification_channels
    ADD COLUMN approved_by text,
    ADD COLUMN approved_at timestamptz;
