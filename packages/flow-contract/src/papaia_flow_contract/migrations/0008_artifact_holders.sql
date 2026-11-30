-- Artifacts named by events end with the run data of their events (DS-02,
-- DS-09, AR-62; ADR 0097).
--
-- events.released_at: every run started from the event (its first run and
-- its replays) had its payload erased; the event no longer holds the
-- artifacts it names.
-- replays: runs started by replaying an event; they read the artifacts of
-- the event like its first run and hold them until they are erased.
-- events_artifacts: finds the events naming an artifact without a scan.
-- artifacts_execution: finds the artifacts uploaded for the executions of
-- a run ("<run>:<step>:<attempt>").

ALTER TABLE flow_providers.events ADD COLUMN released_at timestamptz;

CREATE TABLE flow_providers.replays (
    run_id bigint PRIMARY KEY,
    seq bigint NOT NULL REFERENCES flow_providers.events (seq),
    replayed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX replays_event ON flow_providers.replays (seq);

CREATE INDEX events_run ON flow_providers.events (run_id) WHERE run_id IS NOT NULL;
CREATE INDEX events_artifacts ON flow_providers.events
    USING gin (string_to_array(envelope ->> 'flowartifacts', ' '))
    WHERE envelope ? 'flowartifacts';
CREATE INDEX artifacts_execution ON flow_providers.artifacts (execution text_pattern_ops)
    WHERE execution IS NOT NULL;
