-- Audit outbox of the platform (PLT-19, FLO-52; ADR 0132).
--
-- In the stack every entry of the governance chain and every operator action
-- is also written here as one papaia.audit/1 row, in the transaction of the
-- entry; flow-control delivers the rows in order to the audit store of the
-- platform and deletes a row only after it was acknowledged. The tables are
-- the ones of the audit writer of the platform kit (its statements name them
-- without a schema, so they live in public). Standalone they stay empty.
--
-- A role that writes entries may take the next number and insert; reading,
-- changing and deleting rows is left to the delivering role (flow-control).
CREATE TABLE IF NOT EXISTS public.audit_outbox_state (
    id smallint PRIMARY KEY CHECK (id = 1),
    last_source_seq bigint NOT NULL CHECK (last_source_seq >= 0));
INSERT INTO public.audit_outbox_state (id, last_source_seq) VALUES (1, 0)
    ON CONFLICT (id) DO NOTHING;
CREATE TABLE IF NOT EXISTS public.audit_outbox (
    source_seq bigint PRIMARY KEY CHECK (source_seq >= 1),
    created_at text NOT NULL,
    body text NOT NULL);
