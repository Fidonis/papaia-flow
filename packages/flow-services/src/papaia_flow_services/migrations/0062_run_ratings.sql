-- The rating of the result of a run (ADR 0245), written by flow-control: one
-- per run, the last one counts. It names neither who rated nor when, so the
-- row leads to nobody. It goes with the payload of the run.
CREATE TABLE flow_api.run_ratings (
    run_id bigint PRIMARY KEY,
    rating text NOT NULL CHECK (rating IN ('up', 'down'))
);
