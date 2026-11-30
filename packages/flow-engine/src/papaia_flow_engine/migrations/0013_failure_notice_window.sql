-- Rate bound of the failure handler (ADR 0116): the handler round counts the
-- handler runs it started for a workflow within a window of time.
CREATE INDEX failure_notices_handled ON flow_exec.failure_notices (at)
    WHERE handler_run IS NOT NULL;
