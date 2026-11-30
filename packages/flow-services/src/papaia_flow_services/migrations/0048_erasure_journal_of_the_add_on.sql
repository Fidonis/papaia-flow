-- The erasure journal is named after the add-on (ADR 0182): the core binds
-- <backup target>/erasure-journal/papaia-flow.jsonl into the writer services
-- of the add-on, and every line names the module papaia-flow. The applied seq
-- of the earlier journal flow.jsonl belongs to that file and is dropped: a
-- database that applied it starts the new journal from its first line. No
-- release carried the earlier name.
DELETE FROM flow_api.erasure_applied WHERE module = 'flow';
ALTER TABLE flow_api.erasure_applied DROP CONSTRAINT erasure_applied_module_check;
ALTER TABLE flow_api.erasure_applied
    ADD CONSTRAINT erasure_applied_module_check CHECK (module = 'papaia-flow');
