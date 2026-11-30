-- Break-glass activations (SE-27, P-12; ADR 0060): the realm role
-- flow-breakglass grants nothing without an active row here. At most four
-- hours, with a reason; payloads only after a second person confirmed.
CREATE TABLE flow_access.breakglass (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person text NOT NULL CHECK (octet_length(person) BETWEEN 1 AND 255),
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 1000),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    until timestamptz NOT NULL,
    payload_confirmed_by text,
    payload_confirmed_at timestamptz,
    payload_confirm_reason text CHECK (octet_length(payload_confirm_reason) <= 1000),
    ended_by text,
    ended_at timestamptz,
    CHECK (until > created_at AND until <= created_at + interval '4 hours'),
    CHECK (payload_confirmed_by IS NULL OR payload_confirmed_by <> person),
    CHECK ((payload_confirmed_by IS NULL) = (payload_confirmed_at IS NULL)),
    CHECK ((payload_confirmed_by IS NULL) = (payload_confirm_reason IS NULL)),
    CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE INDEX breakglass_active ON flow_access.breakglass (person) WHERE ended_at IS NULL;

-- Support views (SE-55, P-13; ADR 0060): a person with the folder role
-- support opens the payload of one service or owner run with a reason, for
-- at most 60 minutes. Every row is a line of the monthly report.
CREATE TABLE flow_access.support_views (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person text NOT NULL CHECK (octet_length(person) BETWEEN 1 AND 255),
    run_id bigint NOT NULL,
    folder text NOT NULL,
    data_class text NOT NULL,
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 1000),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    until timestamptz NOT NULL,
    CHECK (until > created_at AND until <= created_at + interval '60 minutes')
);
CREATE INDEX support_views_by_person_run ON flow_access.support_views (person, run_id);
CREATE INDEX support_views_by_month ON flow_access.support_views (created_at);
