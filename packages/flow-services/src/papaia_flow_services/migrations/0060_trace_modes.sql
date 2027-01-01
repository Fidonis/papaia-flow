-- What runs may leave at the collector of traces (ADR 0240), written by
-- flow-control: one row for the installation and one per workflow somebody
-- changed. No row: 'quality'.
--
-- changed_at is part of the rule: a run created before it never leaves
-- anything again, also after the mode was switched back. So only a real change
-- moves it.
CREATE TABLE flow_api.trace_modes (
    scope text PRIMARY KEY
        CHECK (scope = 'installation' OR scope ~ '^workflow:[a-z][a-z0-9-]{0,62}$'),
    mode text NOT NULL CHECK (mode IN ('off', 'quality')),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
