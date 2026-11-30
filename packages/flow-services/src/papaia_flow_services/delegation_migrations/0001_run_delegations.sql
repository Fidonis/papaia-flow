-- The delegation flow.run of a person (FL-15, D-09; FLO-29, PLT-17, PLT-58).
--
-- One active row per person: the offline token of the client flow-engine,
-- sealed with AES-256-GCM, associated data client_id, sub, id and purposes
-- (sicherheit 1.10, ISB-P13), so a writer of the database can neither move
-- the material to another person nor widen its purposes. The key lives
-- outside the database in the volume flow-delegation-key (backup: exclude);
-- key_id names it. Revoked and expired rows keep their record without the
-- material. Only flow-control (owner) has privileges on this schema.

CREATE SCHEMA flow_delegation;
REVOKE ALL ON SCHEMA flow_delegation FROM PUBLIC;

CREATE TABLE flow_delegation.delegations (
    delegation_id uuid PRIMARY KEY,
    sub text NOT NULL CHECK (octet_length(sub) BETWEEN 1 AND 255),
    client_id text NOT NULL CHECK (client_id = 'flow-engine'),
    purposes text[] NOT NULL CHECK (purposes = ARRAY['flow.run']),
    granted_at timestamptz NOT NULL,
    grant_auth_time timestamptz NOT NULL CHECK (grant_auth_time <= granted_at + interval '5 seconds'),
    sealed_refresh bytea CHECK (length(sealed_refresh) BETWEEN 29 AND 20000),
    key_id text NOT NULL CHECK (key_id ~ '^[0-9a-f]{16}$'),
    idle_expires_at timestamptz NOT NULL,
    max_expires_at timestamptz NOT NULL CHECK (idle_expires_at <= max_expires_at),
    last_redeemed_at timestamptz,
    redemptions bigint NOT NULL DEFAULT 0 CHECK (redemptions >= 0),
    state text NOT NULL CHECK (state IN ('active', 'revoked', 'expired')),
    revoked_at timestamptz,
    revoked_by text CHECK (octet_length(revoked_by) <= 255),
    reason text CHECK (reason IN ('person', 'replaced', 'inactive', 'emergency_stop',
                                  'idp_refused', 'restore', 'expired')),
    -- Only an active row holds material; an ended row names when and why.
    CHECK ((state = 'active') = (sealed_refresh IS NOT NULL)),
    CHECK ((state = 'active') = (revoked_at IS NULL AND reason IS NULL))
);
REVOKE ALL ON flow_delegation.delegations FROM PUBLIC;
CREATE UNIQUE INDEX delegations_one_active ON flow_delegation.delegations (sub)
    WHERE state = 'active';

-- The session a person run was started from (RE-15a): when papaia-lifecycle
-- reports session_ended for it, the run halts before its next target call.
CREATE TABLE flow_delegation.run_sessions (
    run_id bigint PRIMARY KEY,
    sub text NOT NULL CHECK (octet_length(sub) BETWEEN 1 AND 255),
    sid text NOT NULL CHECK (octet_length(sid) BETWEEN 1 AND 255),
    ended_at timestamptz
);
REVOKE ALL ON flow_delegation.run_sessions FROM PUBLIC;
CREATE INDEX run_sessions_session ON flow_delegation.run_sessions (sub, sid);
