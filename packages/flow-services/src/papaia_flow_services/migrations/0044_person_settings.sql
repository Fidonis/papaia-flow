-- The group "Abläufe" of the personal area (FL-28, FLO-41-A1; ADR 0175): the
-- start page greeting and the default folder of a person. One row per person,
-- written by flow-api for the person of the token only (the personal area and
-- Flow's own route write the same row); the revision is the entity tag.
CREATE TABLE flow_api.person_settings (
    person_id text PRIMARY KEY CHECK (person_id ~ '^[!-~]{1,255}$'),
    greeting boolean NOT NULL DEFAULT true,
    default_folder text CHECK (octet_length(default_folder) BETWEEN 1 AND 255),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
