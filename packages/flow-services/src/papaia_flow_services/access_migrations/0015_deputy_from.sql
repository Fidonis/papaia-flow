-- The one deputy record of the suite (N-08, FLO-41-A5; ADR 0175): a deputy
-- is in force from valid_from up to until. Records made before start at
-- their creation.
ALTER TABLE flow_access.delegations ADD COLUMN valid_from timestamptz;
UPDATE flow_access.delegations SET valid_from = created_at;
ALTER TABLE flow_access.delegations
    ALTER COLUMN valid_from SET DEFAULT clock_timestamp(),
    ALTER COLUMN valid_from SET NOT NULL,
    ADD CONSTRAINT delegations_from_before_until CHECK (valid_from < until);
