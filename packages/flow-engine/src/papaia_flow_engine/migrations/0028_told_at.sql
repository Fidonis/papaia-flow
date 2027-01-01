-- Whether the people who entered something into a run had been told of debug
-- before (ADR 0246).
--
-- runs.told_at: up to which moment the releases of debug were known to
-- everybody who has entered something so far. The year 9999: nobody has entered
-- anything, as in a run of a schedule. NULL: somebody had not been told, or it is
-- not known, as for every run from before this migration; such a run never
-- leaves content. It only ever moves towards less.

ALTER TABLE flow_exec.runs ADD COLUMN told_at timestamptz;

CREATE FUNCTION flow_exec.told_at_shrinks() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.told_at IS NOT NULL AND (OLD.told_at IS NULL OR NEW.told_at > OLD.told_at) THEN
        RAISE EXCEPTION 'told_at of run % never grows', OLD.run_id USING ERRCODE = 'FX003';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER runs_told_at_shrinks BEFORE UPDATE OF told_at ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.told_at_shrinks();
