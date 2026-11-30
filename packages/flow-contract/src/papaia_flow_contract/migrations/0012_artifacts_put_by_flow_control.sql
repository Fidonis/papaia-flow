-- Artifacts that flow-control puts for an `artifact.put@1` step (ADR 0125).
--
-- They live in the store of ADR 0096 with its expiry and its erasure: bound
-- to the execution of the step ("<run>:<step>:<attempt>"), never to a
-- subscription. No provider uploaded them, so `provider` is empty; every
-- other artifact keeps naming its provider.

ALTER TABLE flow_providers.artifacts ALTER COLUMN provider DROP NOT NULL;
ALTER TABLE flow_providers.artifacts ADD CONSTRAINT artifacts_owner
    CHECK (provider IS NOT NULL OR (execution IS NOT NULL AND subscription IS NULL));
