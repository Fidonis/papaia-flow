-- The confirmation of a break-glass activation follows the four-eyes setting
-- of the platform (E-18, ADR 0186): while it is off, the activating person
-- may confirm the access to payloads; flow-api refuses it while it is on and
-- the chain flags it `selbstfreigabe` otherwise. The table check that refused
-- it whatever the setting goes.
ALTER TABLE flow_access.breakglass DROP CONSTRAINT breakglass_check1;
