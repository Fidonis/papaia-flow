-- Data-subject rights and retention on run data (DS-09, DS-02, GW-30 to
-- GW-32; ADR 0087, ADR 0088).
--
-- * runs.erased_at: the payload of the run was erased (Art. 17 request or the
--   retention purge). Input, output, the rendered step configurations and the
--   person who started the run are gone; state, workflow, digest and times
--   stay until the metadata is dropped (GW-32).
-- * runs.restricted: processing is restricted (Art. 18). An unfinished run
--   pauses and is not released by a kill switch; the payload is shown to
--   nobody until the restriction is lifted.
-- * run_daily: counts of runs whose metadata was dropped, per day of their
--   end, workflow and state (GW-32: "danach aggregiert").
--
-- A finished run stays immutable (AR-04) with two exceptions, each allowed
-- only for the run the transaction names: the erasure (flow_exec.erase) may
-- clear the payload columns once, and a restriction (flow_exec.restrict) may
-- switch the flag. Every other column must stay as it is.

ALTER TABLE flow_exec.runs
    ADD COLUMN erased_at timestamptz,
    ADD COLUMN restricted boolean NOT NULL DEFAULT false;
CREATE INDEX runs_payload_kept ON flow_exec.runs (run_id)
    WHERE finished_at IS NOT NULL AND erased_at IS NULL;
CREATE INDEX runs_erased ON flow_exec.runs (finished_at) WHERE erased_at IS NOT NULL;
CREATE INDEX runs_started_by ON flow_exec.runs (started_by) WHERE started_by <> '';

CREATE TABLE flow_exec.run_daily (
    day       date NOT NULL,
    workflow  text NOT NULL,
    state     text NOT NULL,
    runs      bigint NOT NULL CHECK (runs >= 0),
    PRIMARY KEY (day, workflow, state)
);

CREATE OR REPLACE FUNCTION flow_exec.runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    old_len int := jsonb_array_length(OLD.steps);
    prefix jsonb;
    payload text[] := ARRAY['input', 'output', 'steps', 'started_by', 'erased_at'];
BEGIN
    IF OLD.finished_at IS NOT NULL THEN
        IF current_setting('flow_exec.erase', true) = OLD.run_id::text
           AND OLD.erased_at IS NULL AND NEW.erased_at IS NOT NULL
           AND NEW.input IS NULL AND NEW.output IS NULL AND NEW.started_by = ''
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
