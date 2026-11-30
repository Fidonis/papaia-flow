-- Recovery and failure handling (AR-30, ADR 0116).
--
-- retry_of / origin_run / plan_time: a run that continues a finished run at
-- its first failed step. It is seeded with the step records that succeeded;
-- origin_run is the first attempt of the chain, whose id stays the run part
-- of the idempotency key of every step (AR-13), and plan_time is the start
-- time the planner saw there, so a replay computes the same values.
--
-- live_key: at most one unfinished run per key (a trigger that signals or
-- starts). Unlike start_key the key is free again once the run has ended.
--
-- failed_step / error_class / error_code: why a run failed or timed out,
-- written before it ends, for the run search and the failure handler. NULL
-- for runs that ended before this migration: they start no handler.
--
-- stuck_reason / stuck_since: set by the watchdog round of flow-control.

ALTER TABLE flow_exec.runs
    ADD COLUMN retry_of bigint,
    ADD COLUMN origin_run bigint,
    ADD COLUMN plan_time timestamptz,
    ADD COLUMN live_key text
        CHECK (live_key IS NULL OR octet_length(live_key) BETWEEN 1 AND 200),
    ADD COLUMN failed_step text,
    ADD COLUMN error_class text CHECK (error_class IS NULL OR octet_length(error_class) <= 64),
    ADD COLUMN error_code text CHECK (error_code IS NULL OR octet_length(error_code) <= 100),
    ADD COLUMN stuck_reason text,
    ADD COLUMN stuck_since timestamptz;

CREATE UNIQUE INDEX runs_live_key ON flow_exec.runs (live_key)
    WHERE finished_at IS NULL AND live_key IS NOT NULL;
CREATE INDEX runs_retry_of ON flow_exec.runs (retry_of) WHERE retry_of IS NOT NULL;
CREATE INDEX runs_error_class ON flow_exec.runs (error_class, run_id)
    WHERE error_class IS NOT NULL;
CREATE INDEX runs_stuck ON flow_exec.runs (run_id) WHERE stuck_reason IS NOT NULL;

CREATE OR REPLACE FUNCTION flow_exec.recovery_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.retry_of IS DISTINCT FROM OLD.retry_of
       OR NEW.origin_run IS DISTINCT FROM OLD.origin_run
       OR NEW.plan_time IS DISTINCT FROM OLD.plan_time
       OR NEW.live_key IS DISTINCT FROM OLD.live_key THEN
        RAISE EXCEPTION 'origin of run % is immutable', OLD.run_id USING ERRCODE = 'FX003';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER runs_recovery_immutable BEFORE UPDATE ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.recovery_immutable();

-- One row per run that failed or timed out, written in the transaction that
-- ends it. The failure handler round of flow-control takes the pending rows
-- of finished runs and records the handler run it started, or why it started
-- none. Runs that ended before this migration have no row.
CREATE TABLE flow_exec.failure_notices (
    run_id       bigint PRIMARY KEY,
    at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome      text NOT NULL DEFAULT 'pending' CHECK (octet_length(outcome) BETWEEN 1 AND 64),
    handler      text,
    handler_run  bigint
);
CREATE INDEX failure_notices_pending ON flow_exec.failure_notices (run_id)
    WHERE outcome = 'pending';
