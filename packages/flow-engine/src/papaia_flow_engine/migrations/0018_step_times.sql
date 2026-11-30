-- Start and end of each step for the run view (FL-07; FLO-08-A1).
--
-- started_at is set when a step leaves 'pending' for the first time (claim,
-- wait, mark) and kept across later attempts; finished_at is set when the
-- step succeeds or fails and cleared when it goes back to 'pending' for
-- another attempt. A trigger keeps both, so no path that moves a step can
-- forget them. Steps a continued run takes over from the earlier attempt
-- (ADR 0116) carry neither: they did not run in this run.

ALTER TABLE flow_exec.step_states
    ADD COLUMN started_at timestamptz,
    ADD COLUMN finished_at timestamptz;

CREATE FUNCTION flow_exec.step_times() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF OLD.status = 'pending' AND NEW.started_at IS NULL THEN
            NEW.started_at := clock_timestamp();
        END IF;
        IF NEW.status IN ('succeeded', 'failed') THEN
            NEW.finished_at := clock_timestamp();
        ELSIF NEW.status = 'pending' THEN
            NEW.finished_at := NULL;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER step_times BEFORE UPDATE OF status ON flow_exec.step_states
    FOR EACH ROW EXECUTE FUNCTION flow_exec.step_times();
