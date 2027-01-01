-- The rating of the result of a run (ADR 0245), written by flow-control: one
-- per run, the last one counts. It says neither who rated nor when. The run
-- names who started it, so the rating can hint at a person inside Flow. It goes
-- with the payload of the run.
CREATE TABLE flow_api.run_ratings (
    run_id bigint PRIMARY KEY,
    rating text NOT NULL CHECK (rating IN ('up', 'down'))
);
