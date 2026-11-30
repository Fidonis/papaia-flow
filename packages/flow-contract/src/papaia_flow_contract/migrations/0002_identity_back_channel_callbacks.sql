-- Provider identity, back channel and callbacks (WP8, ADR 0034, ADR 0035).
--
-- * providers.trust: platform, operator or external (SE-91: external signs
--   only asymmetrically). providers.reach: direct call or back channel
--   (AR-61: the registry decides, not the workflow). providers.signing_keys:
--   ed25519 public keys in base64 (v1a); shared secrets live in the key
--   store, never here.
-- * delivery_ids: replay lock of signed deliveries for 24 h (P-28, T-39).
-- * action_jobs: action calls for providers on the back channel (AR-61);
--   a job waits for fetch until fetch_by (GW-59), then the step fails with
--   provider_unavailable; a fetched job is leased to one instance until the
--   deadline of the call.
-- * callbacks: one-time token of an asynchronous action, valid until the
--   deadline of the step (P-29); only the hash is stored.

ALTER TABLE flow_providers.providers
    ADD COLUMN trust text NOT NULL DEFAULT 'operator'
        CHECK (trust IN ('platform', 'operator', 'external')),
    ADD COLUMN reach text NOT NULL DEFAULT 'direct' CHECK (reach IN ('direct', 'back_channel')),
    ADD COLUMN signing_keys text[] NOT NULL DEFAULT '{}';

CREATE TABLE flow_providers.delivery_ids (
    provider text NOT NULL,
    msg_id   text NOT NULL CHECK (octet_length(msg_id) <= 256),
    seen_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (provider, msg_id)
);
CREATE INDEX delivery_ids_seen ON flow_providers.delivery_ids (seen_at);

CREATE TABLE flow_providers.action_jobs (
    id            text PRIMARY KEY,
    provider      text NOT NULL REFERENCES flow_providers.providers (name),
    action        text NOT NULL,
    call          jsonb NOT NULL,
    run_id        bigint NOT NULL,
    fence         bigint NOT NULL,
    repeatability text NOT NULL CHECK (repeatability IN ('safe', 'idempotent', 'at_most_once')),
    state         text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'fetched', 'answered', 'expired', 'cancelled')),
    created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    fetch_by      timestamptz NOT NULL,
    deadline      timestamptz NOT NULL,
    instance      bigint REFERENCES flow_providers.instances (id),
    fetched_at    timestamptz,
    answer        jsonb,
    answered_at   timestamptz
);
CREATE INDEX action_jobs_queued ON flow_providers.action_jobs (provider, created_at)
    WHERE state = 'queued';

CREATE TABLE flow_providers.callbacks (
    id          text PRIMARY KEY,
    token_hash  bytea NOT NULL,
    provider    text NOT NULL REFERENCES flow_providers.providers (name),
    run_id      bigint NOT NULL,
    fence       bigint NOT NULL,
    deadline    timestamptz NOT NULL,
    used_at     timestamptz,
    answer      jsonb
);
