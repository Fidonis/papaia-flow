-- Planned runs, operator audit and the kill-switch review (WP5, WP6).
--
-- * runs.planned: the plan of the run grows step by step; a planner (the
--   interpreter) is asked for the next steps (ADR 0029). Steps already
--   planned stay immutable: the plan may only be extended at its end.
-- * runs.input / output: trigger event of the run and its result.
-- * runs.concurrency_key / admitted: concurrency of a workflow (FA-04); a run
--   that is not admitted yet waits in the queue as 'held'.
-- * step_states.error: class and detail of a failed step, for try/on_error.
-- * audit: operator actions with actor and reason (AR-48, AR-22).
-- * paused -> needs_review: a call that could not be aborted ended under a
--   kill switch (P-10, ADR 0028).

INSERT INTO flow_exec.transitions (source, target) VALUES ('paused', 'needs_review');

ALTER TABLE flow_exec.runs
    ADD COLUMN planned          boolean NOT NULL DEFAULT false,
    ADD COLUMN input            jsonb,
    ADD COLUMN output           jsonb,
    ADD COLUMN concurrency_key  text,
    ADD COLUMN concurrency_max  int NOT NULL DEFAULT 1 CHECK (concurrency_max >= 1),
    ADD COLUMN admitted         boolean NOT NULL DEFAULT true;
CREATE INDEX runs_concurrency ON flow_exec.runs (concurrency_key, run_id)
    WHERE finished_at IS NULL AND concurrency_key IS NOT NULL;

ALTER TABLE flow_exec.step_states ADD COLUMN error jsonb;

CREATE TABLE flow_exec.audit (
    id       bigserial PRIMARY KEY,
    at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    run_id   bigint,
    scope    text,
    action   text NOT NULL,
    actor    text NOT NULL CHECK (actor <> ''),
    reason   text NOT NULL CHECK (reason <> ''),
    detail   jsonb,
    epoch    bigint
);
CREATE INDEX audit_run ON flow_exec.audit (run_id, id);

-- The audit is append-only.
CREATE FUNCTION flow_exec.audit_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'the audit is append-only' USING ERRCODE = 'FX005';
END $$;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON flow_exec.audit
    FOR EACH ROW EXECUTE FUNCTION flow_exec.audit_append_only();

-- AR-04 with growing plans: steps may only be appended.
CREATE OR REPLACE FUNCTION flow_exec.runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    old_len int := jsonb_array_length(OLD.steps);
    prefix jsonb;
BEGIN
    IF OLD.finished_at IS NOT NULL THEN
        RAISE EXCEPTION 'run % is finished in state %', OLD.run_id, OLD.state
            USING ERRCODE = 'FX001';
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
