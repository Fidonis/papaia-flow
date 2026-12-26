-- Who approves a version, as the approval rules of the installation named it
-- when the version was prepared (ADR 0218): the entries that took the place
-- of the slot `reviewer`, frozen with the version. The slot `entry:<n>` is
-- decided by a person the n-th entry names. NULL: the fixed slots.
ALTER TABLE flow_api.releases ADD COLUMN approvers jsonb;

ALTER TABLE flow_api.release_decisions DROP CONSTRAINT release_decisions_slot_check;
ALTER TABLE flow_api.release_decisions ADD CONSTRAINT release_decisions_slot_check
    CHECK (slot IN ('self', 'reviewer', 'data_owner', 'dpo', 'works_council', 'service_account',
                    'adopt', 'confirm', 'entry:1', 'entry:2'));
-- An entry that nobody decided in time is escalated like the reviewer slot.
ALTER TABLE flow_api.release_escalations DROP CONSTRAINT release_escalations_slot_check;
ALTER TABLE flow_api.release_escalations ADD CONSTRAINT release_escalations_slot_check
    CHECK (slot IN ('reviewer', 'data_owner', 'dpo', 'works_council', 'service_account',
                    'entry:1', 'entry:2'));
