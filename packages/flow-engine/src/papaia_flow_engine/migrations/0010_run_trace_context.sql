-- Trace context of a run (OP-29, ADR 0081).
--
-- runs.traceparent: the W3C traceparent of the span that started the run
-- (the API request, the start of a trigger run). Every step of the run
-- continues this trace, and the worker passes it to the provider. A trace
-- id carries no payload and no person.

ALTER TABLE flow_exec.runs ADD COLUMN traceparent text
    CHECK (traceparent IS NULL OR traceparent ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$');
