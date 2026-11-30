-- Notifications to persons: outbox, channels, addresses and preferences
-- (FA-39, FA-37; ADR 0113). Written by flow-control only.

-- Outbound channels of the installation. The task list is built in, always
-- on and has no row. A run whose data class is above ``max_data_class`` sends
-- only a pointer through the channel.
CREATE TABLE flow_api.notification_channels (
    name text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_-]{0,62}$' AND name <> 'tasklist'),
    kind text NOT NULL CHECK (kind IN ('mail')),
    connection text NOT NULL CHECK (connection ~ '^[a-z][a-z0-9-]{0,62}$'),
    max_data_class text NOT NULL DEFAULT 'internal',
    -- The channel leaves the installation (a mailbox outside Flow).
    external boolean NOT NULL DEFAULT true,
    enabled boolean NOT NULL DEFAULT true,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Mail address of a person as the directory reported it; never from run data.
CREATE TABLE flow_api.notification_addresses (
    person_id text PRIMARY KEY CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    mail text NOT NULL CHECK (octet_length(mail) BETWEEN 3 AND 320),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE flow_api.notification_preferences (
    person_id text PRIMARY KEY CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    -- Outbound channels in the order the person wants them; NULL: all.
    channels text[],
    mute_info boolean NOT NULL DEFAULT false,
    locale text CHECK (locale IN ('de', 'en')),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- One row per message. ``dedup_key`` names its origin (run, position and
-- step, or the event of an approval task), so a repeated attempt records
-- nothing new. Subject and body are run data and go with the run.
CREATE TABLE flow_api.notifications (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dedup_key text NOT NULL UNIQUE CHECK (octet_length(dedup_key) BETWEEN 1 AND 1200),
    kind text NOT NULL CHECK (kind IN ('step', 'approval', 'reminder', 'added', 'unreached')),
    run_id bigint NOT NULL,
    step text NOT NULL,
    workflow text NOT NULL,
    folder text NOT NULL,
    started_by text NOT NULL DEFAULT '',
    data_class text NOT NULL,
    urgency text NOT NULL CHECK (urgency IN ('info', 'action', 'urgent')),
    subject text CHECK (char_length(subject) <= 200),
    body text CHECK (char_length(body) <= 4000),
    approval_task bigint REFERENCES flow_api.approval_tasks (id) ON DELETE CASCADE,
    recipients integer NOT NULL CHECK (recipients >= 0),
    undeliverable boolean NOT NULL DEFAULT false,
    -- Codes and counts only, never a value of the run.
    warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL,
    erased_at timestamptz
);
CREATE INDEX notifications_run ON flow_api.notifications (run_id);
CREATE INDEX notifications_task ON flow_api.notifications (approval_task)
    WHERE approval_task IS NOT NULL;

-- One row per notification, person and channel.
CREATE TABLE flow_api.notification_deliveries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    notification_id bigint NOT NULL REFERENCES flow_api.notifications (id) ON DELETE CASCADE,
    person_id text NOT NULL CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    channel text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('full', 'pointer')),
    state text NOT NULL
        CHECK (state IN ('pending', 'held', 'sent', 'failed', 'suppressed', 'read')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    -- Counts the times an operator sent the delivery again; attempts start anew.
    round integer NOT NULL DEFAULT 0 CHECK (round >= 0),
    not_before timestamptz NOT NULL,
    error text CHECK (error ~ '^[a-z][a-z0-9_]{0,39}$'),
    -- A delivery handed to a worker: until when, to whom, and the hash of
    -- the token its report must carry.
    lease_until timestamptz,
    lease_hash bytea CHECK (length(lease_hash) = 32),
    worker text,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    UNIQUE (notification_id, person_id, channel)
);
CREATE INDEX notification_deliveries_due ON flow_api.notification_deliveries (not_before)
    WHERE state = 'pending';
CREATE INDEX notification_deliveries_person
    ON flow_api.notification_deliveries (person_id, notification_id DESC)
    WHERE channel = 'tasklist';
CREATE INDEX notification_deliveries_state ON flow_api.notification_deliveries (state, id);
