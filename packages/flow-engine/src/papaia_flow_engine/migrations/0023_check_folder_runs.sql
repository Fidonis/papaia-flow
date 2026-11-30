-- Runs in the check folder of the smoke (FLO-20-A3; ADR 0176) stay out of
-- the run statistics. The counter of created runs follows the run sequence;
-- the runs of the check folder are counted here and taken off, so the
-- counter stays monotonic when old runs are deleted.
CREATE TABLE flow_exec.check_runs (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    created bigint NOT NULL CHECK (created >= 0)
);
INSERT INTO flow_exec.check_runs (created)
    SELECT count(*) FROM flow_exec.runs
    WHERE folder = 'pruefordner' OR folder LIKE 'pruefordner/%';

-- Whoever starts a run counts it, without a privilege on the counter.
CREATE FUNCTION flow_exec.count_check_run() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, flow_exec AS $$
BEGIN
    UPDATE flow_exec.check_runs SET created = created + 1;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION flow_exec.count_check_run() FROM PUBLIC;
CREATE TRIGGER runs_count_check AFTER INSERT ON flow_exec.runs
    FOR EACH ROW WHEN (NEW.folder = 'pruefordner' OR NEW.folder LIKE 'pruefordner/%')
    EXECUTE FUNCTION flow_exec.count_check_run();
