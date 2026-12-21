-- A connection of a provider that receives (ADR 0201, today webhook) may
-- name no target host: its secret verifies calls that come in. The rule
-- which providers may name none lives in the API.
ALTER TABLE flow_api.connections DROP CONSTRAINT connections_hosts_check;
ALTER TABLE flow_api.connections ADD CONSTRAINT connections_hosts_check
    CHECK (cardinality(hosts) BETWEEN 0 AND 20);
