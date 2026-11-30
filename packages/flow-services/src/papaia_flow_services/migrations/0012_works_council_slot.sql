-- The release slot of the works council (ADR 0073): added when a workflow
-- with employee data needs the active decision of the works council.
ALTER TABLE flow_api.release_decisions DROP CONSTRAINT release_decisions_slot_check;
ALTER TABLE flow_api.release_decisions ADD CONSTRAINT release_decisions_slot_check
    CHECK (slot IN ('self', 'reviewer', 'data_owner', 'dpo', 'works_council', 'adopt', 'confirm'));
ALTER TABLE flow_api.release_escalations DROP CONSTRAINT release_escalations_slot_check;
ALTER TABLE flow_api.release_escalations ADD CONSTRAINT release_escalations_slot_check
    CHECK (slot IN ('reviewer', 'data_owner', 'dpo', 'works_council'));
