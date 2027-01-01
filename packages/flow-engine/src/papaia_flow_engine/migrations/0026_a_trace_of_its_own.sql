-- Every run has a trace of its own (OP-29, ADR 0239).
--
-- runs.traceparent held the span that started the run, so two runs started
-- by one event shared a trace. It now holds a random trace id and the id of
-- the root span of the run, drawn when the run is created. Runs that have not
-- ended get theirs here; an ended run sends nothing any more and is left as
-- it is (and is immutable).

UPDATE flow_exec.runs
    SET traceparent = '00-' || replace(gen_random_uuid()::text, '-', '')
        || '-' || right(replace(gen_random_uuid()::text, '-', ''), 16) || '-01'
    WHERE finished_at IS NULL;
