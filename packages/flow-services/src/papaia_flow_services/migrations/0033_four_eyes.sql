-- The four-eyes setting of the platform as flow-control follows it (E-18;
-- ADR 0151). flow-control reads `approvals.four_eyes` from the platform
-- catalog and records the value in force here; flow-api only reads it to
-- leave the own version out of its author's tasks. No row: on.
CREATE TABLE flow_api.four_eyes (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    setting text NOT NULL CHECK (setting IN ('on', 'off')),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
