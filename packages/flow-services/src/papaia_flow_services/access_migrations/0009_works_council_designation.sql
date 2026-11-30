-- Members of the works council who decide the release slot `works_council`
-- for a folder and every folder below (ADR 0073).
ALTER TABLE flow_access.designations DROP CONSTRAINT designations_kind_check;
ALTER TABLE flow_access.designations ADD CONSTRAINT designations_kind_check
    CHECK (kind IN ('data_owner', 'dpo', 'works_council'));
