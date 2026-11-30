-- One-time references to the secrets of a connection (SE-93, P-41; ADR 0053).
--
-- The worker carries the reference to the provider; only its SHA-256 is
-- stored. A reference is bound to one step execution (run, step, fence), one
-- connection and one provider, redeemable once within 30 s. Rows are kept
-- for the audit of refused redemptions and removed after a day.

CREATE TABLE flow_secrets.references (
    hash bytea PRIMARY KEY CHECK (length(hash) = 32),
    run_id bigint NOT NULL,
    step_id text NOT NULL,
    fence bigint NOT NULL,
    connection text NOT NULL CHECK (connection ~ '^[a-z][a-z0-9-]{0,62}$'),
    provider text NOT NULL CHECK (provider ~ '^[a-z][a-z0-9_]{0,63}$'),
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    redeemed_at timestamptz,
    CHECK (expires_at > issued_at)
);
CREATE INDEX references_issued_at ON flow_secrets.references (issued_at);
