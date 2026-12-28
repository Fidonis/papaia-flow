-- The approval rules of the installation (ADR 0218): what administrators set
-- about the approval of versions. One row, written by flow-control; no row:
-- the fixed rules of the levels, as before. `version` counts the changes and
-- is kept with every release prepared under the rules, so a release names the
-- rules it was decided with after they changed.
CREATE TABLE flow_api.approval_rules (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    version integer NOT NULL CHECK (version > 0),
    document jsonb NOT NULL,
    changed_by text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- NULL: prepared before the rules existed or while no document was stored.
ALTER TABLE flow_api.releases ADD COLUMN rules_version integer;
