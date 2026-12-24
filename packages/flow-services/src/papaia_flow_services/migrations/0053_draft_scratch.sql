-- The author's scratch copy of a draft that is not valid yet (ADR 0215):
-- one per workflow and person, the text as the editor had it, nothing
-- derived. No library, release, trial or run reads it.
CREATE TABLE flow_api.draft_scratch (
    workflow text NOT NULL CHECK (workflow ~ '^[a-z][a-z0-9-]{0,62}$'),
    person text NOT NULL CHECK (person <> ''),
    definition text NOT NULL CHECK (octet_length(definition) BETWEEN 1 AND 1048576),
    base_revision bigint,
    saved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (workflow, person)
);
CREATE INDEX draft_scratch_person ON flow_api.draft_scratch (person);
CREATE INDEX draft_scratch_saved_at ON flow_api.draft_scratch (saved_at);
