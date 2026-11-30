-- Correlation id of a run (PLT-19, FLO-52; ADR 0132).
--
-- The run keeps the X-Papaia-Correlation-Id of the request that started it,
-- so the rows for the audit of the platform written later in the run (the
-- write of a step, the use of a registry account) carry the same id as the
-- start. Only the characters the platform allows (1 to 64 of A-Z, a-z, 0-9
-- and '-'); NULL for runs started before the column existed.
ALTER TABLE flow_exec.runs
    ADD COLUMN correlation_id text,
    ADD CONSTRAINT runs_correlation_id CHECK (
        correlation_id IS NULL OR correlation_id ~ '^[A-Za-z0-9-]{1,64}$'
    );
