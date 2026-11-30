-- One-time references for the polls of a trigger with a connection (ADR 0089).
--
-- A reference is bound either to one step execution (run, step, fence) or to
-- one poll of a subscription (subscription, epoch), never to both.

ALTER TABLE flow_secrets.references
    ALTER COLUMN run_id DROP NOT NULL,
    ALTER COLUMN step_id DROP NOT NULL,
    ALTER COLUMN fence DROP NOT NULL,
    ADD COLUMN subscription text CHECK (subscription ~ '^[A-Za-z0-9._:-]{1,128}$'),
    ADD COLUMN epoch bigint,
    ADD CONSTRAINT references_one_binding CHECK (
        (run_id IS NOT NULL AND step_id IS NOT NULL AND fence IS NOT NULL
         AND subscription IS NULL AND epoch IS NULL)
        OR (run_id IS NULL AND step_id IS NULL AND fence IS NULL
            AND subscription IS NOT NULL AND epoch IS NOT NULL)
    );
