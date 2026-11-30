-- One run per accepted event (AR-53, OP-105, WP7).
--
-- runs.trigger_event: sequence number of the event in flow_providers.events
-- that started the run. Unique, so that starting a run for the same event a
-- second time finds the first run instead of creating another one.

ALTER TABLE flow_exec.runs ADD COLUMN trigger_event bigint UNIQUE;

CREATE OR REPLACE FUNCTION flow_exec.trigger_event_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.trigger_event IS DISTINCT FROM OLD.trigger_event THEN
        RAISE EXCEPTION 'trigger event of run % is immutable', OLD.run_id USING ERRCODE = 'FX003';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER runs_trigger_event_immutable BEFORE UPDATE ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.trigger_event_immutable();
