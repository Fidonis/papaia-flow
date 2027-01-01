-- The run above a run (ADR 0240): the parent of a subflow, the run of a batch.
--
-- runs.above_run is written with the run and never changed; a run continued at
-- its failed step keeps that of its first attempt. NULL: the run stands for
-- itself. 0: not known. That is the value of every run created before this
-- migration, and of one a process of an earlier version creates after it; such a
-- run leaves no trace at a collector.

ALTER TABLE flow_exec.runs ADD COLUMN above_run bigint DEFAULT 0 CHECK (above_run >= 0);

CREATE FUNCTION flow_exec.above_run_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.above_run IS DISTINCT FROM OLD.above_run THEN
        RAISE EXCEPTION 'run above run % is immutable', OLD.run_id USING ERRCODE = 'FX003';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER runs_above_run_immutable BEFORE UPDATE ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.above_run_immutable();
