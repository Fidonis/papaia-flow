-- Notes of a run (ADR 0187): short texts the definition declares, rendered
-- when the walk ends. They are payload: the erasure clears them with input
-- and output, and the guard of 0009 treats them as such.

ALTER TABLE flow_exec.runs ADD COLUMN notes jsonb;

CREATE OR REPLACE FUNCTION flow_exec.runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    old_len int := jsonb_array_length(OLD.steps);
    prefix jsonb;
    payload text[] := ARRAY['input', 'output', 'notes', 'steps', 'started_by', 'erased_at'];
BEGIN
    IF OLD.finished_at IS NOT NULL THEN
        IF current_setting('flow_exec.erase', true) = OLD.run_id::text
           AND OLD.erased_at IS NULL AND NEW.erased_at IS NOT NULL
           AND NEW.input IS NULL AND NEW.output IS NULL AND NEW.notes IS NULL
           AND NEW.started_by = ''
           AND jsonb_array_length(NEW.steps) = old_len
           AND to_jsonb(NEW) - payload = to_jsonb(OLD) - payload
        THEN
            RETURN NEW;
        END IF;
        IF current_setting('flow_exec.restrict', true) = OLD.run_id::text
           AND to_jsonb(NEW) - 'restricted' = to_jsonb(OLD) - 'restricted'
        THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'run % is finished in state %', OLD.run_id, OLD.state
            USING ERRCODE = 'FX001';
    END IF;
    IF NEW.erased_at IS NOT NULL THEN
        RAISE EXCEPTION 'run % is not finished; its payload cannot be erased', OLD.run_id
            USING ERRCODE = 'FX003';
    END IF;
    IF NEW.steps IS DISTINCT FROM OLD.steps THEN
        SELECT coalesce(jsonb_agg(e ORDER BY i), '[]'::jsonb) INTO prefix
            FROM jsonb_array_elements(NEW.steps) WITH ORDINALITY AS t(e, i)
            WHERE i <= old_len;
        IF jsonb_array_length(NEW.steps) < old_len OR prefix <> OLD.steps THEN
            RAISE EXCEPTION 'planned steps of run % are immutable', OLD.run_id
                USING ERRCODE = 'FX003';
        END IF;
    END IF;
    IF NEW.run_id <> OLD.run_id OR NEW.deployment_digest <> OLD.deployment_digest
       OR NEW.workflow <> OLD.workflow OR NEW.folder <> OLD.folder
       OR NEW.planned <> OLD.planned OR NEW.input IS DISTINCT FROM OLD.input THEN
        RAISE EXCEPTION 'identity of run % is immutable', OLD.run_id
            USING ERRCODE = 'FX003';
    END IF;
    IF NEW.state <> OLD.state AND NOT EXISTS (
        SELECT 1 FROM flow_exec.transitions t
        WHERE t.source = OLD.state AND t.target = NEW.state
    ) THEN
        RAISE EXCEPTION 'transition % -> % is not allowed (run %)', OLD.state, NEW.state, OLD.run_id
            USING ERRCODE = 'FX002';
    END IF;
    RETURN NEW;
END $$;
