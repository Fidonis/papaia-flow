-- Who started a run and as which identity mode it runs (M2, ADR 0042):
-- the rights matrix decides on "own runs" (person_id of the starter) and on
-- runs of mode service/owner (folder role support, SE-55).
ALTER TABLE flow_exec.runs
    ADD COLUMN started_by text NOT NULL DEFAULT '' CHECK (octet_length(started_by) <= 255),
    ADD COLUMN run_mode text NOT NULL DEFAULT 'service'
        CHECK (run_mode IN ('caller', 'approver', 'service', 'owner'));
