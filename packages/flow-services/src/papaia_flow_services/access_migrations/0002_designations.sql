-- Designations for approval slots (M2 WP5, ADR 0048): the data owner of a
-- folder (SE-13 level H) and the data protection officer of the
-- installation (level K, folder '/'). A designation names a person
-- (person_id, SE-12 b); it counts for the folder and every folder below.
CREATE TABLE flow_access.designations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('data_owner', 'dpo')),
    person text NOT NULL CHECK (octet_length(person) BETWEEN 1 AND 255),
    folder text NOT NULL REFERENCES flow_access.folders (path),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_by text,
    revoked_at timestamptz,
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL)),
    CHECK (kind <> 'dpo' OR folder = '/')
);
CREATE UNIQUE INDEX designations_active ON flow_access.designations (kind, person, folder)
    WHERE revoked_at IS NULL;
