-- The trace of a run that leaves Flow (ADR 0237).
--
-- runs.own_trace: a random trace id and the id of the root span of the run,
-- as a W3C traceparent, drawn only while an OTLP endpoint is set. Empty
-- otherwise. runs.traceparent keeps its meaning and its value (ADR 0081): the
-- span that started the run.

ALTER TABLE flow_exec.runs ADD COLUMN own_trace text
    CHECK (own_trace IS NULL OR own_trace ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-01$');
