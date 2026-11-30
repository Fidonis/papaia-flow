-- Custody of person subject tokens in flow-control (SE-39 b, AR-43; ADR 0055).
--
-- One row per run of identity `caller`, for the duration of its section:
-- the subject token sealed with AES-256-GCM under a key derived per run from
-- the master key `kid` (outside the database), associated data the run id.
-- UNLOGGED: not in WAL, so not in physical backups or replicas, and emptied
-- after a crash; logical dumps exclude it with --no-unlogged-table-data
-- (runbook). Only flow-control (owner) has privileges on this schema.

CREATE SCHEMA flow_broker;
REVOKE ALL ON SCHEMA flow_broker FROM PUBLIC;

CREATE UNLOGGED TABLE flow_broker.subject_tokens (
    run_id bigint PRIMARY KEY,
    person_id text NOT NULL CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    kid text NOT NULL CHECK (kid ~ '^[a-z0-9][a-z0-9-]{0,31}$'),
    nonce bytea NOT NULL CHECK (length(nonce) = 12),
    sealed bytea NOT NULL CHECK (length(sealed) <= 20000),
    expires_at timestamptz NOT NULL,
    handed_over_at timestamptz NOT NULL,
    section_until timestamptz NOT NULL
);
REVOKE ALL ON flow_broker.subject_tokens FROM PUBLIC;
