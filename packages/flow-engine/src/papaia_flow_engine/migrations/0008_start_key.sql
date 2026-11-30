-- Idempotent starts of runs that flow-control starts itself (FA-33, ADR 0078).
--
-- runs.start_key: a key flow-control gives a run it starts, e.g. one run per
-- chunk of a batch. Unique, so that a start repeated after a crash finds the
-- run started before instead of creating a second one. Immutable like the
-- trigger event.

ALTER TABLE flow_exec.runs ADD COLUMN start_key text UNIQUE
    CHECK (start_key IS NULL OR octet_length(start_key) BETWEEN 1 AND 200);

CREATE OR REPLACE FUNCTION flow_exec.start_key_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.start_key IS DISTINCT FROM OLD.start_key THEN
        RAISE EXCEPTION 'start key of run % is immutable', OLD.run_id USING ERRCODE = 'FX003';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER runs_start_key_immutable BEFORE UPDATE ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.start_key_immutable();
