-- The erasure journal of Flow in the stack (RE-06, RE-65; FL-43): the last
-- seq of <backup target>/erasure-journal/flow.jsonl that this database has
-- applied. A deletion stores the seq of its own line in its transaction;
-- erasure-replay stores each line it applies again. It only rises. Written
-- by flow-control and by the module action of the restore only.
CREATE TABLE flow_api.erasure_applied (
    module text PRIMARY KEY CHECK (module = 'flow'),
    seq bigint NOT NULL CHECK (seq >= 0),
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A revocation of a delegation goes ahead when the local copy of the journal
-- cannot be written (ADR 0160): its line waits here, in the transaction of
-- the revocation, and flow-control writes it on its next round; until then
-- flow-control is not ready. Deletions never wait here: they fail instead.
CREATE TABLE flow_api.erasure_parked (
    id bigserial PRIMARY KEY,
    kind text NOT NULL CHECK (kind = 'revoke'),
    object_ref text NOT NULL CHECK (object_ref ~ '^delegation:[0-9a-f-]{36}$'),
    sub text NOT NULL CHECK (length(sub) BETWEEN 1 AND 255),
    reason text NOT NULL CHECK (reason ~ '^[a-z][a-z0-9_.-]{0,63}$'),
    parked_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
