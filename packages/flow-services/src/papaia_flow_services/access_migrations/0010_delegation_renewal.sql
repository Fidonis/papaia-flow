-- Renewal of a delegation (SE-28, P-14; ADR 0086): the suite deputy record
-- is at most 90 days and renewable. A renewal ends the record and names a
-- new one for at most 90 days from the renewal; ``renews`` points to the
-- record it replaces. A record is replaced at most once.
ALTER TABLE flow_access.delegations
    ADD COLUMN renews bigint REFERENCES flow_access.delegations (id);
CREATE UNIQUE INDEX delegations_renewed_once ON flow_access.delegations (renews)
    WHERE renews IS NOT NULL;
