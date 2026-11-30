-- The release slot of a service account (FL-14, FLO-27-A4; ADR 0152): a
-- release that names a service account in run_as is approved in this slot by
-- a person with the right to assign that account; there is no self approval.
ALTER TABLE flow_api.release_decisions DROP CONSTRAINT release_decisions_slot_check;
ALTER TABLE flow_api.release_decisions ADD CONSTRAINT release_decisions_slot_check
    CHECK (slot IN ('self', 'reviewer', 'data_owner', 'dpo', 'works_council', 'service_account',
                    'adopt', 'confirm'));
ALTER TABLE flow_api.release_escalations DROP CONSTRAINT release_escalations_slot_check;
ALTER TABLE flow_api.release_escalations ADD CONSTRAINT release_escalations_slot_check
    CHECK (slot IN ('reviewer', 'data_owner', 'dpo', 'works_council', 'service_account'));
