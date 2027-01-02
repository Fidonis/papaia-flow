-- Traces to delete at the collector (ADR 0243).
--
-- A row per trace of a run that was erased or dropped. The database writes it
-- itself, in the transaction that erases the run and whoever does it. So no
-- trace is lost, and an erasure neither waits for the collector nor fails with
-- it. It is sent twice; only after the second answer the row goes, and the run
-- forgets its trace ids.
--
-- step: 1 or 2, the time it is sent next. tries: how often this step failed.

CREATE TABLE flow_exec.trace_deletions (
    trace_id text PRIMARY KEY CHECK (trace_id ~ '^[0-9a-f]{32}$'),
    run_id   bigint NOT NULL,
    step     smallint NOT NULL DEFAULT 1 CHECK (step IN (1, 2)),
    tries    int NOT NULL DEFAULT 0 CHECK (tries >= 0),
    due_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    since    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX trace_deletions_due ON flow_exec.trace_deletions (tries, due_at);

CREATE FUNCTION flow_exec.delete_trace() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO flow_exec.trace_deletions (trace_id, run_id)
        VALUES (substr(OLD.own_trace, 4, 32), OLD.run_id)
        ON CONFLICT (trace_id) DO NOTHING;
    RETURN NULL;
END $$;
CREATE TRIGGER runs_erased_delete_trace AFTER UPDATE OF erased_at ON flow_exec.runs
    FOR EACH ROW WHEN (OLD.erased_at IS NULL AND NEW.erased_at IS NOT NULL
                       AND OLD.own_trace IS NOT NULL)
    EXECUTE FUNCTION flow_exec.delete_trace();
CREATE TRIGGER runs_dropped_delete_trace AFTER DELETE ON flow_exec.runs
    FOR EACH ROW WHEN (OLD.own_trace IS NOT NULL)
    EXECUTE FUNCTION flow_exec.delete_trace();

-- Runs erased before this migration.
INSERT INTO flow_exec.trace_deletions (trace_id, run_id)
    SELECT substr(own_trace, 4, 32), run_id FROM flow_exec.runs
    WHERE erased_at IS NOT NULL AND own_trace IS NOT NULL
    ON CONFLICT (trace_id) DO NOTHING;

-- The third change a finished run takes: one that was erased forgets its trace
-- ids (flow_exec.forget_trace), nothing else. The rest is as in 0024.
CREATE OR REPLACE FUNCTION flow_exec.runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    old_len int := jsonb_array_length(OLD.steps);
    prefix jsonb;
    payload text[] := ARRAY['input', 'output', 'notes', 'steps', 'started_by', 'erased_at'];
    traces text[] := ARRAY['own_trace', 'traceparent'];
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
        IF current_setting('flow_exec.forget_trace', true) = OLD.run_id::text
           AND OLD.erased_at IS NOT NULL
           AND NEW.own_trace IS NULL AND NEW.traceparent IS NULL
           AND to_jsonb(NEW) - traces = to_jsonb(OLD) - traces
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

-- Its trace was deleted the second time. The run is locked before the order,
-- as an erasure and a drop of the run do it, and each run in a transaction of
-- its own: two that wait for each other would end one of them.
CREATE FUNCTION flow_exec.forget_trace(id text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    gone bigint;
BEGIN
    SELECT run_id INTO gone FROM flow_exec.trace_deletions WHERE trace_id = id AND step = 2;
    IF NOT FOUND THEN
        RETURN;
    END IF;
    PERFORM set_config('flow_exec.forget_trace', gone::text, true);
    UPDATE flow_exec.runs SET own_trace = NULL, traceparent = NULL
        WHERE run_id = gone AND erased_at IS NOT NULL
          AND substr(own_trace, 4, 32) = id;
    PERFORM set_config('flow_exec.forget_trace', '', true);
    DELETE FROM flow_exec.trace_deletions WHERE trace_id = id AND step = 2;
END $$;

-- How many are open, and nothing else, for the console (flow-api).
CREATE VIEW flow_exec.open_trace_deletions AS
    SELECT count(*) AS count FROM flow_exec.trace_deletions;
