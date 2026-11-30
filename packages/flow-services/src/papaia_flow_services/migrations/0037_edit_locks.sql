-- The edit lock of a workflow draft (FL-04 no. 9 and 14, FLO-04-A8; ADR
-- 0166). The editor takes it when it opens a workflow and renews it while it
-- stays open; it ends when the editor is left or when it was not renewed in
-- time. While a person holds it, every save of a draft of that workflow by
-- anyone else is refused (FLOW-DRAFT-LOCKED). One row per workflow; an
-- expired row counts as no lock and is replaced by the next taker.
CREATE TABLE flow_api.edit_locks (
    workflow text PRIMARY KEY CHECK (workflow ~ '^[a-z][a-z0-9-]{0,62}$'),
    holder text NOT NULL CHECK (octet_length(holder) BETWEEN 1 AND 255),
    taken_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > taken_at)
);
