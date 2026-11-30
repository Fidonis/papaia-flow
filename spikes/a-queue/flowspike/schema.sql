-- M0 spike (a): queue schema. Throw-away; see spikes/a-queue/README.md.
--
-- Hot queue table without foreign keys (OP-10), journal (AR-04), attempt
-- marker before every at_most_once call (AR-13), leadership epoch used to
-- fence every write of flow-control (OP-116).

CREATE TABLE IF NOT EXISTS leadership (
    id      int PRIMARY KEY CHECK (id = 1),
    epoch   bigint NOT NULL,
    holder  text,
    since   timestamptz
);
INSERT INTO leadership VALUES (1, 0, NULL, clock_timestamp()) ON CONFLICT DO NOTHING;

CREATE SEQUENCE IF NOT EXISTS fence_seq;
CREATE SEQUENCE IF NOT EXISTS run_seq;

CREATE TABLE IF NOT EXISTS runs (
    run_id        bigint PRIMARY KEY,
    release       text NOT NULL,
    definition    jsonb NOT NULL,
    state         text NOT NULL,
    state_format  int NOT NULL DEFAULT 1,
    outputs       jsonb NOT NULL DEFAULT '[]',
    created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at   timestamptz,
    schedule_key  text UNIQUE
);

CREATE TABLE IF NOT EXISTS queue (
    run_id       bigint PRIMARY KEY,
    step_idx     int NOT NULL,
    state        text NOT NULL,            -- queued | waiting | running | needs_review
    repeat       text NOT NULL,            -- safe | idempotent | at_most_once
    due_at       timestamptz NOT NULL,
    lease_until  timestamptz,
    fence        bigint,
    worker       text,
    attempt      int NOT NULL DEFAULT 0,
    enqueued_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    claimed_at   timestamptz
) WITH (fillfactor = 70,
        autovacuum_vacuum_scale_factor = 0.0,
        autovacuum_vacuum_threshold = 1000,
        autovacuum_vacuum_cost_delay = 0,
        autovacuum_analyze_scale_factor = 0.0,
        autovacuum_analyze_threshold = 1000);

-- Partial indexes on the rows the assignment and the reaper look at.
CREATE INDEX IF NOT EXISTS queue_ready ON queue (due_at) WHERE state IN ('queued', 'waiting');
CREATE INDEX IF NOT EXISTS queue_lease ON queue (lease_until) WHERE state = 'running';

CREATE TABLE IF NOT EXISTS journal (
    id          bigserial PRIMARY KEY,
    run_id      bigint NOT NULL,
    step_idx    int,
    from_state  text,
    to_state    text NOT NULL,
    fence       bigint,
    epoch       bigint,
    worker      text,
    at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    due_at      timestamptz,
    note        text
);
CREATE INDEX IF NOT EXISTS journal_run ON journal (run_id);
CREATE INDEX IF NOT EXISTS journal_at ON journal (at);

CREATE TABLE IF NOT EXISTS attempt_marks (
    run_id    bigint NOT NULL,
    step_idx  int NOT NULL,
    attempt   int NOT NULL,
    fence     bigint NOT NULL,
    at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, step_idx, attempt)
);

-- NOTIFY is only a wake-up call (OP-09); identical payloads in one
-- transaction are folded by PostgreSQL.
CREATE OR REPLACE FUNCTION queue_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state = 'queued' AND NEW.due_at <= clock_timestamp() THEN
        PERFORM pg_notify('flow_queue', '');
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS queue_notify ON queue;
CREATE TRIGGER queue_notify AFTER INSERT OR UPDATE OF state ON queue
    FOR EACH ROW EXECUTE FUNCTION queue_notify();

-- End states are immutable (AR-04).
CREATE OR REPLACE FUNCTION runs_terminal_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state IN ('succeeded', 'failed', 'cancelled', 'timed_out') THEN
        RAISE EXCEPTION 'run % is in end state %', OLD.run_id, OLD.state;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS runs_terminal_guard ON runs;
CREATE TRIGGER runs_terminal_guard BEFORE UPDATE ON runs
    FOR EACH ROW EXECUTE FUNCTION runs_terminal_guard();

-- Test-harness helper standing in for flow-ingress: create a run and its
-- first queue row in one transaction.
CREATE OR REPLACE FUNCTION enqueue_run(p_release text, p_def jsonb, p_delay_s float8)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    rid bigint := nextval('run_seq');
    first jsonb := p_def->'steps'->0;
    idx int := 0;
    st text := 'queued';
    due timestamptz := clock_timestamp() + make_interval(secs => p_delay_s);
BEGIN
    IF first->>'kind' = 'wait' THEN
        idx := 1;
        st := 'waiting';
        due := clock_timestamp() + make_interval(secs => (first->>'s')::float8);
    ELSIF p_delay_s > 0 THEN
        st := 'waiting';
    END IF;
    INSERT INTO runs (run_id, release, definition, state) VALUES (rid, p_release, p_def, st);
    INSERT INTO queue (run_id, step_idx, state, repeat, due_at)
        VALUES (rid, idx, st, coalesce(p_def->'steps'->idx->>'repeat', 'at_most_once'), due);
    INSERT INTO journal (run_id, step_idx, from_state, to_state, note)
        VALUES (rid, idx, NULL, st, 'created');
    RETURN rid;
END $$;
