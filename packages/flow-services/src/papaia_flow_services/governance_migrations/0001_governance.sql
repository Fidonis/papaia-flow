-- Governance chain (SE-60, M2 WP6, ADR 0046).
--
-- * chain: append-only, hash-chained entries. Each entry is a canonical JSON
--   text (body); hash = sha256(prev_hash || body). Entries are written only
--   by flow_gov.append, which serialises writers on the head row.
-- * anchors: signed anchors of the head (P-25: hourly), written by the
--   leader of flow-control with its anchor key.
-- * export_position: how far the continuous export to the SIEM got (OP-73).
--
-- A database administrator can still disable the triggers and rewrite rows;
-- the chain, the signed anchors and the exported copy outside the database
-- make that detectable (T-13), not impossible.
CREATE SCHEMA flow_gov;

CREATE TABLE flow_gov.chain (
    seq bigint PRIMARY KEY CHECK (seq > 0),
    at timestamptz NOT NULL,
    body text NOT NULL,
    prev_hash bytea NOT NULL CHECK (length(prev_hash) = 32),
    hash bytea NOT NULL UNIQUE CHECK (length(hash) = 32)
);

CREATE TABLE flow_gov.head (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    seq bigint NOT NULL,
    hash bytea NOT NULL
);
INSERT INTO flow_gov.head VALUES (true, 0, decode(repeat('00', 32), 'hex'));

CREATE TABLE flow_gov.anchors (
    seq bigint PRIMARY KEY,
    hash bytea NOT NULL,
    at timestamptz NOT NULL,
    key_id text NOT NULL,
    signature bytea NOT NULL
);

CREATE TABLE flow_gov.export_position (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    seq bigint NOT NULL
);
INSERT INTO flow_gov.export_position VALUES (true, 0);

CREATE FUNCTION flow_gov.append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'the governance chain is append-only' USING ERRCODE = 'FX006';
END
$$;
CREATE TRIGGER chain_append_only BEFORE UPDATE OR DELETE ON flow_gov.chain
    FOR EACH ROW EXECUTE FUNCTION flow_gov.append_only();
CREATE TRIGGER chain_no_truncate BEFORE TRUNCATE ON flow_gov.chain
    FOR EACH STATEMENT EXECUTE FUNCTION flow_gov.append_only();
CREATE TRIGGER anchors_append_only BEFORE UPDATE OR DELETE ON flow_gov.anchors
    FOR EACH ROW EXECUTE FUNCTION flow_gov.append_only();
CREATE TRIGGER anchors_no_truncate BEFORE TRUNCATE ON flow_gov.anchors
    FOR EACH STATEMENT EXECUTE FUNCTION flow_gov.append_only();

-- The only way to write an entry. SECURITY DEFINER: flow-api gets EXECUTE on
-- this function, never a privilege on the tables.
CREATE FUNCTION flow_gov.append(
    p_action text, p_object_kind text, p_object text, p_actor text, p_detail jsonb
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    h record;
    s bigint;
    t timestamptz := clock_timestamp();
    b text;
    nh bytea;
BEGIN
    IF p_action !~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$' THEN
        RAISE EXCEPTION 'invalid action %', p_action USING ERRCODE = '22023';
    END IF;
    IF p_detail IS NOT NULL AND jsonb_typeof(p_detail) <> 'object' THEN
        RAISE EXCEPTION 'detail must be an object' USING ERRCODE = '22023';
    END IF;
    SELECT seq, hash INTO h FROM flow_gov.head FOR UPDATE;
    s := h.seq + 1;
    b := jsonb_build_object(
        'seq', s,
        'at', to_char(t AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'action', p_action,
        'object_kind', p_object_kind,
        'object', p_object,
        'actor', p_actor,
        'detail', coalesce(p_detail, '{}'::jsonb)
    )::text;
    nh := sha256(h.hash || convert_to(b, 'UTF8'));
    INSERT INTO flow_gov.chain (seq, at, body, prev_hash, hash) VALUES (s, t, b, h.hash, nh);
    UPDATE flow_gov.head SET seq = s, hash = nh;
    RETURN s;
END
$$;
REVOKE ALL ON FUNCTION flow_gov.append(text, text, text, text, jsonb) FROM PUBLIC;
