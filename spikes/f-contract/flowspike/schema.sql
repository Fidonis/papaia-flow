-- Spike (f) Flow-side tables. Minimal stand-in for the event table of spike (a),
-- which runs in parallel and could not be reused (recorded in MP-f).

CREATE TABLE IF NOT EXISTS provider_instances (
    instance_id   text PRIMARY KEY,
    provider      text NOT NULL,
    session       text NOT NULL,
    last_seen     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id               text PRIMARY KEY,
    provider         text NOT NULL,
    trigger          text NOT NULL,
    delivery         text NOT NULL CHECK (delivery IN ('push', 'pull', 'stream')),
    config           jsonb NOT NULL,
    position         text,
    lease_instance   text,
    lease_epoch      bigint NOT NULL DEFAULT 0,
    lease_expires    timestamptz,
    disturbed_since  timestamptz,
    next_poll        timestamptz NOT NULL DEFAULT now(),
    -- token bucket for GW-53
    tokens           double precision NOT NULL DEFAULT 200,
    tokens_at        timestamptz NOT NULL DEFAULT now(),
    next_seq         bigint NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS events (
    pk            bigserial PRIMARY KEY,
    subscription  text NOT NULL,
    source        text NOT NULL,
    event_id      text NOT NULL,
    seq           bigint NOT NULL,
    epoch         bigint NOT NULL,
    instance      text NOT NULL,
    envelope      jsonb NOT NULL,
    received_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (source, event_id)
);

-- One run per accepted event, created in the same transaction.
CREATE TABLE IF NOT EXISTS runs (
    pk            bigserial PRIMARY KEY,
    event_pk      bigint NOT NULL UNIQUE,
    subscription  text NOT NULL,
    state         text NOT NULL DEFAULT 'pending',
    created_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS runs_pending ON runs (subscription) WHERE state = 'pending';

CREATE TABLE IF NOT EXISTS poll_jobs (
    id            bigserial PRIMARY KEY,
    subscription  text NOT NULL,
    epoch         bigint NOT NULL,
    worker        text,
    lease_expires timestamptz,
    state         text NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS action_jobs (
    id              text PRIMARY KEY,
    provider        text NOT NULL,
    action          text NOT NULL,
    retry           text NOT NULL CHECK (retry IN ('safe', 'idempotent', 'at_most_once')),
    mode            text NOT NULL CHECK (mode IN ('direct', 'backchannel')),
    execution       text NOT NULL,
    idempotency_key text NOT NULL,
    input           jsonb NOT NULL,
    state           text NOT NULL DEFAULT 'pending',
    attempts        int NOT NULL DEFAULT 0,
    lease_owner     text,
    lease_expires   timestamptz,
    result          jsonb,
    history         jsonb NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS artifacts (
    ref           text PRIMARY KEY,
    sha256        text NOT NULL,
    size          bigint NOT NULL,
    subscription  text,
    execution     text,
    content       bytea NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Fault injection for the harness (spike only).
CREATE TABLE IF NOT EXISTS faults (
    name       text PRIMARY KEY,
    remaining  int NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    name   text PRIMARY KEY,
    value  text NOT NULL
);

CREATE TABLE IF NOT EXISTS lease_log (
    pk            bigserial PRIMARY KEY,
    subscription  text NOT NULL,
    instance      text NOT NULL,
    epoch         bigint NOT NULL,
    at            timestamptz NOT NULL DEFAULT clock_timestamp()
);
