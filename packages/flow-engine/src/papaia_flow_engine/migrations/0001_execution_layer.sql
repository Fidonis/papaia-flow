-- Execution layer of papaia Flow (WP4). Only papaia_flow_engine touches the
-- schema flow_exec (AR-03).
--
-- * runs: one row per run, bound to one deployment digest (AR-05); state
--   changes only along part 1.3 (table transitions) and every change writes a
--   journal row in the same statement (AR-04). A finished run is immutable.
-- * queue: hot table, one row per unfinished run, no foreign keys, aggressive
--   autovacuum (OP-10). Deleted when the run finishes.
-- * journal: partitioned by month; history is cleaned by dropping partitions.
-- * attempt_marks: written directly before a call, under a valid lease (AR-13).

CREATE SCHEMA flow_exec;

CREATE TABLE flow_exec.leadership (
    id      int PRIMARY KEY CHECK (id = 1),
    epoch   bigint NOT NULL,
    holder  text,
    since   timestamptz
);
INSERT INTO flow_exec.leadership VALUES (1, 0, NULL, NULL);

CREATE SEQUENCE flow_exec.fence_seq;
CREATE SEQUENCE flow_exec.journal_seq;

-- Run automaton of part 1.3 with the additions of ADR 0026.
CREATE TABLE flow_exec.transitions (
    source  text NOT NULL,
    target  text NOT NULL,
    PRIMARY KEY (source, target)
);
INSERT INTO flow_exec.transitions (source, target) VALUES
    ('queued', 'running'), ('queued', 'cancelled'),
    ('running', 'waiting'), ('running', 'needs_reauth'), ('running', 'needs_review'),
    ('running', 'succeeded'), ('running', 'failed'), ('running', 'cancelled'),
    ('running', 'timed_out'), ('running', 'paused'),
    ('waiting', 'running'), ('waiting', 'paused'), ('waiting', 'cancelled'),
    ('waiting', 'timed_out'),
    ('needs_reauth', 'running'), ('needs_reauth', 'cancelled'),
    ('needs_review', 'running'), ('needs_review', 'succeeded'), ('needs_review', 'cancelled'),
    ('paused', 'running'), ('paused', 'cancelled'),
    ('failed', 'compensating'), ('cancelled', 'compensating'),
    ('compensating', 'compensated'), ('compensating', 'compensation_failed');

CREATE TABLE flow_exec.runs (
    run_id                bigint PRIMARY KEY,
    workflow              text NOT NULL,
    folder                text NOT NULL,
    deployment_digest     text NOT NULL CHECK (deployment_digest ~ '^sha256:[0-9a-f]{64}$'),
    state_format          int NOT NULL DEFAULT 1,
    state                 text NOT NULL DEFAULT 'queued' CHECK (state IN (
                              'queued', 'running', 'waiting', 'needs_reauth', 'needs_review',
                              'paused', 'succeeded', 'failed', 'cancelled', 'timed_out',
                              'compensating', 'compensated', 'compensation_failed')),
    position              int NOT NULL DEFAULT 0,
    wait_reason           text,
    steps                 jsonb NOT NULL,
    compensation_pending  jsonb NOT NULL DEFAULT '[]',
    compensated           jsonb NOT NULL DEFAULT '[]',
    deadline              timestamptz,
    created_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at           timestamptz
);
CREATE SEQUENCE flow_exec.run_seq OWNED BY flow_exec.runs.run_id;
ALTER TABLE flow_exec.runs ALTER COLUMN run_id SET DEFAULT nextval('flow_exec.run_seq');
CREATE INDEX runs_deadline ON flow_exec.runs (deadline)
    WHERE finished_at IS NULL AND deadline IS NOT NULL;

CREATE TABLE flow_exec.step_states (
    run_id    bigint NOT NULL,
    idx       int NOT NULL,
    status    text NOT NULL DEFAULT 'pending' CHECK (status IN (
                  'pending', 'claimed', 'marked', 'waiting', 'unclear', 'succeeded', 'failed')),
    attempts  int NOT NULL DEFAULT 0,
    not_sent  int NOT NULL DEFAULT 0,
    output    jsonb,
    PRIMARY KEY (run_id, idx)
);

CREATE TABLE flow_exec.queue (
    run_id       bigint PRIMARY KEY,
    idx          int NOT NULL,
    folder       text NOT NULL,
    workflow     text NOT NULL,
    provider     text,
    capability   text,
    state        text NOT NULL CHECK (state IN ('ready', 'leased', 'waiting', 'held')),
    due_at       timestamptz,
    lease_until  timestamptz,
    deadline     timestamptz,
    fence        bigint,
    worker       text,
    marked       boolean NOT NULL DEFAULT false,
    enqueued_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (state <> 'ready' OR due_at IS NOT NULL),
    CHECK (state <> 'leased' OR (lease_until IS NOT NULL AND fence IS NOT NULL))
) WITH (
    fillfactor = 70,
    autovacuum_vacuum_scale_factor = 0.0,
    autovacuum_vacuum_threshold = 1000,
    autovacuum_vacuum_cost_delay = 0,
    autovacuum_analyze_scale_factor = 0.0,
    autovacuum_analyze_threshold = 1000
);
CREATE INDEX queue_ready ON flow_exec.queue (due_at) WHERE state = 'ready';
CREATE INDEX queue_waiting ON flow_exec.queue (due_at) WHERE state = 'waiting';
CREATE INDEX queue_lease ON flow_exec.queue (lease_until) WHERE state = 'leased';

CREATE TABLE flow_exec.attempt_marks (
    run_id   bigint NOT NULL,
    idx      int NOT NULL,
    attempt  int NOT NULL,
    fence    bigint NOT NULL,
    worker   text,
    at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, idx, fence)
);

CREATE TABLE flow_exec.kill_switches (
    scope   text PRIMARY KEY CHECK (scope ~ '^(global|folder:.+|workflow:.+|provider:.+|capability:.+)$'),
    since   timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason  text
);

CREATE TABLE flow_exec.journal (
    id      bigint NOT NULL DEFAULT nextval('flow_exec.journal_seq'),
    run_id  bigint NOT NULL,
    source  text,
    target  text NOT NULL,
    cause   text NOT NULL,
    epoch   bigint,
    at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (id, at)
) PARTITION BY RANGE (at);
CREATE TABLE flow_exec.journal_default PARTITION OF flow_exec.journal DEFAULT;
CREATE INDEX journal_run ON flow_exec.journal (run_id, id);

-- Monthly journal partitions; cleanup drops whole partitions (OP-10).
CREATE FUNCTION flow_exec.ensure_journal_partition(p_month date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
    first date := date_trunc('month', p_month)::date;
    name text := 'journal_' || to_char(first, 'YYYYMM');
BEGIN
    EXECUTE format(
        'CREATE TABLE IF NOT EXISTS flow_exec.%I PARTITION OF flow_exec.journal '
        'FOR VALUES FROM (%L) TO (%L)',
        name, first, (first + interval '1 month')::date);
    RETURN name;
END $$;

CREATE FUNCTION flow_exec.drop_journal_partitions_before(p_month date) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE
    part record;
    dropped int := 0;
BEGIN
    FOR part IN
        SELECT c.relname
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE i.inhparent = 'flow_exec.journal'::regclass
          AND n.nspname = 'flow_exec'
          AND c.relname ~ '^journal_[0-9]{6}$'
          AND to_date(substr(c.relname, 9), 'YYYYMM') < date_trunc('month', p_month)::date
    LOOP
        EXECUTE format('DROP TABLE flow_exec.%I', part.relname);
        dropped := dropped + 1;
    END LOOP;
    RETURN dropped;
END $$;

SELECT flow_exec.ensure_journal_partition(current_date);
SELECT flow_exec.ensure_journal_partition((current_date + interval '1 month')::date);

-- AR-04: allowed transitions only, finished runs immutable, identity fixed.
CREATE FUNCTION flow_exec.runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.finished_at IS NOT NULL THEN
        RAISE EXCEPTION 'run % is finished in state %', OLD.run_id, OLD.state
            USING ERRCODE = 'FX001';
    END IF;
    IF NEW.run_id <> OLD.run_id OR NEW.deployment_digest <> OLD.deployment_digest
       OR NEW.workflow <> OLD.workflow OR NEW.folder <> OLD.folder
       OR NEW.steps <> OLD.steps THEN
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
CREATE TRIGGER runs_guard BEFORE UPDATE ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.runs_guard();

-- AR-04: the journal row is written by the same statement as the state.
CREATE FUNCTION flow_exec.runs_journal() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_cause text := nullif(current_setting('flow_exec.cause', true), '');
    v_epoch bigint := nullif(current_setting('flow_exec.epoch', true), '')::bigint;
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO flow_exec.journal (run_id, source, target, cause, epoch)
            VALUES (NEW.run_id, NULL, NEW.state, coalesce(v_cause, 'created'), v_epoch);
    ELSIF NEW.state <> OLD.state THEN
        IF v_cause IS NULL THEN
            RAISE EXCEPTION 'state change of run % without cause', NEW.run_id
                USING ERRCODE = 'FX004';
        END IF;
        INSERT INTO flow_exec.journal (run_id, source, target, cause, epoch)
            VALUES (NEW.run_id, OLD.state, NEW.state, v_cause, v_epoch);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER runs_journal AFTER INSERT OR UPDATE OF state ON flow_exec.runs
    FOR EACH ROW EXECUTE FUNCTION flow_exec.runs_journal();

-- NOTIFY is only a wake-up call (OP-09); payloads are folded per transaction.
CREATE FUNCTION flow_exec.queue_notify() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state = 'ready' AND NEW.due_at <= clock_timestamp() THEN
        PERFORM pg_notify('flow_exec_ready', '');
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER queue_notify AFTER INSERT OR UPDATE OF state, due_at ON flow_exec.queue
    FOR EACH ROW EXECUTE FUNCTION flow_exec.queue_notify();

CREATE FUNCTION flow_exec.is_killed(
    p_folder text, p_workflow text, p_provider text, p_capability text
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM flow_exec.kill_switches k
        WHERE k.scope = 'global'
           OR k.scope = 'folder:' || p_folder
           OR k.scope = 'workflow:' || p_workflow
           OR k.scope = 'provider:' || p_provider
           OR k.scope = 'capability:' || p_capability)
$$;
