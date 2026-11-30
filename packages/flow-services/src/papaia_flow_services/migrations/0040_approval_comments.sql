-- The comment of a decision on an approval task (FL-08, FLO-09-A1).
--
-- Optional on an approval, required on a rejection (checked by flow-control).
-- The comment belongs to the run's data: it is shown in the run view to
-- whoever sees the run's payload, erased with the run and never part of the
-- run's output. The audit chain names its SHA-256 only.

ALTER TABLE flow_api.approval_votes
    ADD COLUMN comment text CHECK (comment IS NULL OR char_length(comment) BETWEEN 1 AND 1000);
