-- Built-in secret store (SE-21, SE-22; ADR 0051).
--
-- * data_keys: one data key per connection, wrapped with the master key
--   `kid` (AES-256-GCM, associated data connection and kid). Master keys are
--   files outside the database.
-- * secret_values: values sealed with the data key of their connection
--   (AES-256-GCM, associated data connection and name). Write-only: only
--   flow-control (owner) reads this schema; flow-api and flow-ingress have no
--   privilege on it.

CREATE SCHEMA flow_secrets;
REVOKE ALL ON SCHEMA flow_secrets FROM PUBLIC;

CREATE TABLE flow_secrets.data_keys (
    connection text PRIMARY KEY CHECK (connection ~ '^[a-z][a-z0-9-]{0,62}$'),
    kid text NOT NULL CHECK (kid ~ '^[a-z0-9][a-z0-9-]{0,31}$'),
    nonce bytea NOT NULL CHECK (length(nonce) = 12),
    wrapped bytea NOT NULL CHECK (length(wrapped) = 48),
    wrapped_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE flow_secrets.secret_values (
    connection text NOT NULL REFERENCES flow_secrets.data_keys (connection),
    name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]{0,62}$'),
    nonce bytea NOT NULL CHECK (length(nonce) = 12),
    sealed bytea NOT NULL,
    version integer NOT NULL DEFAULT 1,
    set_by text NOT NULL,
    set_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (connection, name)
);
