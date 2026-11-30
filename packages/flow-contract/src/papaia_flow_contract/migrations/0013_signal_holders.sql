-- An event that woke waiting runs holds its payload and its artifacts like
-- an event that started a run (DS-02, PLT-66; ADR 0097, ADR 0106): the step
-- output of each woken run holds the envelope. The event is released, and
-- its envelope becomes the tombstone, when every run it started or woke had
-- its payload erased. Written by the consumer in the transaction that
-- consumes the event; ids only, no content.
CREATE TABLE flow_providers.signals (
    seq bigint NOT NULL REFERENCES flow_providers.events (seq),
    run_id bigint NOT NULL CHECK (run_id > 0),
    signalled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (seq, run_id)
);
CREATE INDEX signals_run ON flow_providers.signals (run_id);
