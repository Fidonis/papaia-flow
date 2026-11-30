-- State of the console shared by every replica of flow-api (FLO-01; ADR
-- 0178): sessions, sign-ins and decisions waiting for their callback, the
-- answers to decisions and the back-channel logout tokens already used.
--
-- A row is found by the SHA-256 of its handle (cookie, state or id), never
-- the handle itself; its content is sealed with a key derived from a cookie
-- only the browser holds, so no token, code verifier or cookie is stored in
-- clear. sid and subject are SHA-256 digests too, for a back-channel logout.
-- Unlogged: a crash empties it (persons sign in again, the identity
-- provider spares the password) and logical dumps leave it out with
-- --no-unlogged-table-data, so a restore never brings back an ended session.
-- version grows with every save: a save names the version it read, so a
-- replica holding an older copy never overwrites a newer one.
CREATE UNLOGGED TABLE flow_api.console_state (
    kind text NOT NULL CHECK (kind IN ('session', 'login', 'decision', 'result', 'logout')),
    key text NOT NULL CHECK (key ~ '^[0-9a-f]{64}$'),
    sealed bytea NOT NULL CHECK (octet_length(sealed) <= 65536),
    ends_at timestamptz NOT NULL,
    sid text CHECK (sid ~ '^[0-9a-f]{64}$'),
    subject text CHECK (subject ~ '^[0-9a-f]{64}$'),
    version bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (kind, key)
);
CREATE INDEX console_state_ends ON flow_api.console_state (kind, ends_at);
CREATE INDEX console_state_sid ON flow_api.console_state (sid) WHERE sid IS NOT NULL;
CREATE INDEX console_state_subject ON flow_api.console_state (subject) WHERE subject IS NOT NULL;
