-- Every approval follows the four-eyes setting of the platform (E-18,
-- ADR 0186). While it is off, the person who proposed a version of a lookup
-- table or of the settings of a workflow decides it, and one person may fill
-- several slots of a release; flow-control refuses all of this while it is
-- on and flags it `selbstfreigabe` in the chain otherwise. The table checks
-- that refused it whatever the setting go.
ALTER TABLE flow_api.release_decisions
    DROP CONSTRAINT release_decisions_release_id_person_key;
ALTER TABLE flow_api.lookup_tables DROP CONSTRAINT lookup_tables_check1;
ALTER TABLE flow_api.workflow_settings DROP CONSTRAINT workflow_settings_check1;
