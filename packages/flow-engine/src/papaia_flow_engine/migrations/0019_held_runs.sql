-- Held runs (FL-41, FLO-31-A1/A2; ADR 0157).
--
-- A run whose step used its attempts, or whose at_most_once step was told to
-- try later, pauses with held_reason set. Neither a released kill switch, a
-- lifted restriction nor an approval releases it: a person continues it
-- ("Fortsetzen"), which clears held_reason. holds counts the holds of the
-- run, so each hold tells the responsible person once.

ALTER TABLE flow_exec.runs
    ADD COLUMN held_reason text CHECK (held_reason IN ('retries_exhausted')),
    ADD COLUMN holds int NOT NULL DEFAULT 0 CHECK (holds >= 0),
    ADD CONSTRAINT runs_held_paused CHECK (held_reason IS NULL OR state = 'paused');
