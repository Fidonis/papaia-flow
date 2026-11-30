-- Recertification (SE-29, P-16, T-21; ADR 0062). Every binding, right of
-- use and delegation is confirmed again after 12 months (folders with
-- levels G/T) or 6 months (H/K), counted from its creation or last
-- confirmation; after a grace of 30 days changes and activations in its
-- folder and below are locked until it is confirmed or revoked.
CREATE TABLE flow_access.certifications (
    kind text NOT NULL CHECK (kind IN ('binding', 'use_right', 'delegation')),
    ref bigint NOT NULL,
    certified_by text NOT NULL CHECK (octet_length(certified_by) BETWEEN 1 AND 255),
    certified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    note text CHECK (octet_length(note) <= 1000),
    PRIMARY KEY (kind, ref)
);

CREATE TABLE flow_access.recert_campaigns (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_by text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    items integer NOT NULL CHECK (items >= 0)
);
