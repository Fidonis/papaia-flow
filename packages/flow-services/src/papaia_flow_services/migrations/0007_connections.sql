-- Connections as approved objects (SE-23, SE-58; ADR 0052).
--
-- A connection is bound to one provider, one effect class (read, write or
-- send: one database account per class), its target hosts and its scope
-- (tables or paths). Every change is a new version; a version is approved by
-- an administrator who did not create it and, from data class `personal` on,
-- by the data owner of the folder of the connection. The highest approved
-- version is the one in force; workflows use it without a new release (the
-- lock file names a connection by name and contract, never its hosts).
-- Written by flow-control only; flow-api reads.

CREATE TABLE flow_api.connections (
    name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9-]{0,62}$'),
    version integer NOT NULL CHECK (version > 0),
    contract text NOT NULL CHECK (contract ~ '^[a-z][a-z0-9_]{0,63}@[1-9][0-9]*$'),
    provider text NOT NULL CHECK (provider ~ '^[a-z][a-z0-9_]{0,63}$'),
    effect text NOT NULL CHECK (effect IN ('read', 'write', 'send')),
    hosts text[] NOT NULL CHECK (cardinality(hosts) BETWEEN 1 AND 20),
    scope text[] NOT NULL DEFAULT '{}' CHECK (cardinality(scope) <= 100),
    data_class text NOT NULL,
    folder text NOT NULL DEFAULT '/',
    config jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(config) = 'object'),
    state text NOT NULL DEFAULT 'proposed'
        CHECK (state IN ('proposed', 'approved', 'rejected', 'superseded')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    approved_at timestamptz,
    PRIMARY KEY (name, version)
);
CREATE UNIQUE INDEX connections_in_force ON flow_api.connections (name)
    WHERE state = 'approved';

CREATE TABLE flow_api.connection_decisions (
    name text NOT NULL,
    version integer NOT NULL,
    slot text NOT NULL CHECK (slot IN ('admin', 'data_owner')),
    person text NOT NULL CHECK (octet_length(person) BETWEEN 1 AND 255),
    decision text NOT NULL CHECK (decision IN ('approve', 'reject')),
    reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 2000),
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (name, version, slot),
    FOREIGN KEY (name, version) REFERENCES flow_api.connections (name, version)
);
