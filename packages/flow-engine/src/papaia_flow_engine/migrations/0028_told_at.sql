-- Whether the people who entered something into a run had been told of debug
-- before (ADR 0246).
--
-- runs.told_at: up to which moment the releases of debug were known to
-- everybody who has entered something so far. The year 9999: nobody has entered
-- anything, as in a run of a schedule. NULL: somebody had not been told, or it is
-- not known, as for every run from before this migration; such a run never
-- leaves content. It only ever moves towards less. Written only while an OTLP
-- endpoint is set; an installation without one keeps the column empty.
--
-- told_restores.at: the last restore of a database. What somebody entered between
-- the backup and the restore is not known, so told_at of a run created before it
-- counts as empty. Runs are not changed for it: a finished one cannot be.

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

CREATE TABLE flow_exec.told_restores (
    id int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    at timestamptz NOT NULL
);

-- told_at of a run as it counts.
CREATE FUNCTION flow_exec.told(r flow_exec.runs) RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN r.created_at > coalesce(
        (SELECT at FROM flow_exec.told_restores), '-infinity') THEN r.told_at END
$$;

-- The state of a run with every run above it, for one that starts with its
-- input: what was entered at the top may be in the input below. Empty when one
-- of them is, or is gone or not known.
CREATE FUNCTION flow_exec.told_of_line(asked bigint) RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE line AS (
        SELECT run_id, above_run, flow_exec.told(runs) AS told_at
        FROM flow_exec.runs WHERE run_id = asked
        UNION ALL
        SELECT above.run_id, above.above_run, flow_exec.told(above)
        FROM line LEFT JOIN flow_exec.runs above
            ON above.run_id = line.above_run AND above.run_id < line.run_id
        WHERE line.above_run IS NOT NULL
    )
    SELECT CASE WHEN bool_and(told_at IS NOT NULL) THEN min(told_at) END FROM line
$$;
