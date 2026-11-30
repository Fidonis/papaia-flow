-- Environments, promotion and rollback (M2 WP7, ADR 0049).
--
-- One installation serves exactly one environment (AR-36). Its database
-- records the environment on the first start of flow-control; flow-control
-- and flow-api refuse to start with another one, so a `test` stack cannot be
-- pointed at the database of `prod`.
CREATE TABLE flow_api.installation (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A promotion (AR-37) is a submission in the target installation; it names
-- where the definition comes from. The claim is not trusted for anything but
-- the record: the target plans, classifies and approves on its own.
ALTER TABLE flow_api.releases ADD COLUMN promoted_from jsonb;

-- A promotion that would need no release here (level G, cosmetic change) is
-- confirmed in slot `confirm` (rights matrix 3.3: "Promotion nach prod").
ALTER TABLE flow_api.release_decisions DROP CONSTRAINT release_decisions_slot_check;
ALTER TABLE flow_api.release_decisions ADD CONSTRAINT release_decisions_slot_check
    CHECK (slot IN ('self', 'reviewer', 'data_owner', 'dpo', 'adopt', 'confirm'));
