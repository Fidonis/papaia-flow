-- Data-subject requests (DS-09, ADR 0087).
--
-- One row per request the data protection officer filed: kind, the
-- reference of the case, the person and the identifiers searched for, the
-- runs and state entries named, who filed it and what was done. Written by
-- flow-control only; flow-api lists the rows. The export of an access request
-- is built when it is fetched and never stored. Rows are deleted after three
-- years (Art. 5 (2) GDPR: showing how a request was handled).
CREATE TABLE flow_api.subject_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('access', 'erasure', 'restriction', 'lift_restriction')),
    reference text NOT NULL CHECK (octet_length(reference) BETWEEN 1 AND 800),
    person_id text NOT NULL DEFAULT '' CHECK (octet_length(person_id) <= 800),
    identifiers text[] NOT NULL DEFAULT '{}' CHECK (cardinality(identifiers) <= 20),
    run_ids bigint[] NOT NULL DEFAULT '{}' CHECK (cardinality(run_ids) <= 500),
    state_entries jsonb NOT NULL DEFAULT '[]',
    requested_by text NOT NULL CHECK (requested_by <> ''),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    done_at timestamptz,
    result jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX subject_requests_by_person ON flow_api.subject_requests (person_id)
    WHERE person_id <> '';
CREATE INDEX subject_requests_by_age ON flow_api.subject_requests (requested_at);
