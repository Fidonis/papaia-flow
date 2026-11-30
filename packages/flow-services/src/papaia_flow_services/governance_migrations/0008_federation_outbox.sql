-- Outbox of the federated governance events (ADR 0085,
-- docs/federation/governance-events-v1.md).
--
-- * outbox: one signed event per chain entry and per anchor, in the order
--   they are delivered (pos). The id comes from source, kind and seq, so
--   filling again after a crash adds nothing. The outbox is derived from the
--   chain and the anchors and can be filled again from them; delivered rows
--   are pruned after a while.
-- * outbox_position: how far the outbox was filled (entries, anchors) and
--   delivered, with the last delivery failure.
CREATE TABLE flow_gov.outbox (
    pos bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id text NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('entry', 'anchor')),
    seq bigint NOT NULL CHECK (seq > 0),
    line text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (kind, seq)
);

-- An event is never changed once written.
CREATE FUNCTION flow_gov.outbox_unchanged() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'events in the outbox are not changed' USING ERRCODE = 'FX006';
END
$$;
CREATE TRIGGER outbox_unchanged BEFORE UPDATE ON flow_gov.outbox
    FOR EACH ROW EXECUTE FUNCTION flow_gov.outbox_unchanged();

CREATE TABLE flow_gov.outbox_position (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    entry_seq bigint NOT NULL DEFAULT 0,
    anchor_seq bigint NOT NULL DEFAULT 0,
    delivered_pos bigint NOT NULL DEFAULT 0,
    attempts int NOT NULL DEFAULT 0,
    last_error text NOT NULL DEFAULT '',
    last_attempt_at timestamptz
);
INSERT INTO flow_gov.outbox_position (one) VALUES (true);
