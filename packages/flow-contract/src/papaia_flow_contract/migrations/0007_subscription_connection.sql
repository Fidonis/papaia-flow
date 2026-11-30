-- The connection of a trigger (ADR 0089).
--
-- A trigger of a workflow may name an approved connection, like a step. The
-- subscription keeps its name only; flow-control hands the provider the
-- connection's settings and a reference to its secrets when it polls (pull)
-- or when the provider that holds the lease asks for it (stream, push).

ALTER TABLE flow_providers.subscriptions
    ADD COLUMN connection text CHECK (connection ~ '^[a-z][a-z0-9-]{0,62}$');
