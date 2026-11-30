-- Named identity of a run (FL-14, D-06; FLO-28, PLT-15).
--
-- Every run acts as a named person or as a declared service account of
-- Flow. trigger_kind says how the run was started, identity_kind and subject
-- whom it acts as: the person's sub, or svc-flow-<purpose>. Never empty and
-- never a collective value. initiator_azp and initiator_sub name who caused
-- the start (a module acting for a person); they are no identity of the run.
--
-- Runs started before this migration have no identity (NULL); every new run
-- has one, the execution layer refuses a start without it.

ALTER TABLE flow_exec.runs
    ADD COLUMN trigger_kind text,
    ADD COLUMN identity_kind text,
    ADD COLUMN subject text,
    ADD COLUMN initiator_azp text,
    ADD COLUMN initiator_sub text,
    ADD CONSTRAINT runs_identity_named CHECK (
        (identity_kind IS NULL AND subject IS NULL AND trigger_kind IS NULL)
        OR (
            trigger_kind IN ('manual', 'form', 'webhook', 'schedule', 'event', 'module')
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
