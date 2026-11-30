-- Flow side of the provider contract v1alpha (WP7, ADR 0008, ADR 0009, ADR 0031).
--
-- * providers: registry of installed providers with manifest and state (AR-34).
-- * instances: running provider instances with session token hash and heartbeat
--   (GW-58). The heartbeat is the arrival of GET /provider/v1/subscriptions.
-- * subscriptions: one trigger binding of a deployed workflow, leased to exactly
--   one instance with an epoch (AR-63, OP-06); position marker (AR-54);
--   overflow rule (OP-104); token bucket of the rate limit (GW-53).
-- * events: accepted events in order of acceptance; consumed when the run is
--   started (AR-53).
-- * event_keys: deduplication of (source, id) for GW-26.
-- * artifacts: large payloads up to GW-02 (AR-62).
-- * audit: append-only record of dropped events and lease changes (OP-104).

CREATE SCHEMA flow_providers;

CREATE TABLE flow_providers.providers (
    name text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_]{0,63}$'),
    manifest jsonb NOT NULL,
    manifest_digest text NOT NULL CHECK (manifest_digest ~ '^sha256:[0-9a-f]{64}$'),
    state text NOT NULL DEFAULT 'accepted' CHECK (state IN ('proposed', 'accepted', 'suspended')),
    endpoint text,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE flow_providers.instances (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL REFERENCES flow_providers.providers (name),
    instance text NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    contract text NOT NULL,
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_heartbeat timestamptz NOT NULL DEFAULT clock_timestamp(),
    disturbed boolean NOT NULL DEFAULT false,
    closed boolean NOT NULL DEFAULT false
);
CREATE INDEX instances_provider ON flow_providers.instances (provider) WHERE NOT closed;

CREATE TABLE flow_providers.subscriptions (
    id text PRIMARY KEY CHECK (id ~ '^[A-Za-z0-9._:-]{1,128}$'),
    provider text NOT NULL REFERENCES flow_providers.providers (name),
    trigger text NOT NULL,
    trigger_version int NOT NULL DEFAULT 1,
    config jsonb NOT NULL DEFAULT '{}',
    source text NOT NULL,
    workflow text NOT NULL,
    folder text NOT NULL,
    deployment_digest text NOT NULL,
    overflow text NOT NULL DEFAULT 'block' CHECK (overflow IN ('block', 'drop_oldest', 'drop_newest')),
    overlap text NOT NULL DEFAULT 'allow' CHECK (overlap IN ('allow', 'queue', 'skip')),
    rate_per_s float8 NOT NULL DEFAULT 2 CHECK (rate_per_s > 0 AND rate_per_s <= 50),
    rate_burst int NOT NULL DEFAULT 200 CHECK (rate_burst >= 1),
    active boolean NOT NULL DEFAULT true,
    position text CHECK (octet_length(position) <= 4096),
    epoch bigint NOT NULL DEFAULT 0,
    lease_instance bigint REFERENCES flow_providers.instances (id),
    lease_until timestamptz,
    bucket_tokens float8,
    bucket_at timestamptz,
    dropped bigint NOT NULL DEFAULT 0,
    poll_due timestamptz
);
CREATE INDEX subscriptions_lease ON flow_providers.subscriptions (lease_instance);

CREATE TABLE flow_providers.events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subscription text NOT NULL REFERENCES flow_providers.subscriptions (id),
    source text NOT NULL,
    event_id text NOT NULL,
    envelope jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    consumed boolean NOT NULL DEFAULT false,
    dropped boolean NOT NULL DEFAULT false,
    run_id bigint
);
CREATE INDEX events_open ON flow_providers.events (subscription, seq) WHERE NOT consumed;

CREATE TABLE flow_providers.event_keys (
    source text NOT NULL,
    event_id text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (source, event_id)
);
CREATE INDEX event_keys_age ON flow_providers.event_keys (received_at);

CREATE TABLE flow_providers.artifacts (
    ref text PRIMARY KEY,
    provider text NOT NULL REFERENCES flow_providers.providers (name),
    subscription text REFERENCES flow_providers.subscriptions (id),
    execution text,
    data bytea NOT NULL,
    size bigint NOT NULL CHECK (size <= 26214400),
    sha256 text NOT NULL,
    media_type text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz,
    referenced boolean NOT NULL DEFAULT false
);

CREATE TABLE flow_providers.audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    subscription text,
    instance bigint,
    action text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'
);

CREATE FUNCTION flow_providers.audit_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'flow_providers.audit is append-only' USING ERRCODE = 'FX101';
END $$;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON flow_providers.audit
    FOR EACH ROW EXECUTE FUNCTION flow_providers.audit_append_only();
