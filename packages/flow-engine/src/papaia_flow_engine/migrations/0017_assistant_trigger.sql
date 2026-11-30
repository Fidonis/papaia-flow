-- Runs started from a conversation with the assistant (FL-26, ADR 0150).
--
-- trigger_kind 'assistant' is the origin of a run a person started in the
-- assistant: the run acts as that person (or the declared account of a
-- service run), the assistant's client is the initiator. The rest of the
-- rule of migration 0014 stays as it is.

ALTER TABLE flow_exec.runs
    DROP CONSTRAINT runs_identity_named,
    ADD CONSTRAINT runs_identity_named CHECK (
        (identity_kind IS NULL AND subject IS NULL AND trigger_kind IS NULL)
        OR (
            trigger_kind IN ('manual', 'form', 'webhook', 'schedule', 'event', 'module', 'assistant')
            AND identity_kind IN ('person', 'service')
            AND subject IS NOT NULL
            AND length(subject) BETWEEN 1 AND 255
            AND lower(subject) NOT IN ('system', 'flow', 'service', 'admin', 'root', 'anonymous')
            AND (identity_kind = 'person' OR subject ~ '^svc-flow-[a-z][a-z0-9-]{0,53}$')
            AND (identity_kind = 'service' OR trigger_kind NOT IN ('schedule', 'event'))
            AND initiator_azp IS NOT NULL
            AND initiator_sub IS NOT NULL
        )
    );
