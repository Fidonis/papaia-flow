-- Express path of SE-56 d (M2 WP5, ADR 0048): up to level H one reviewer
-- approves at once; the data owner reviews within P-23 (five working days),
-- otherwise flow-control blocks the workflow with its kill switch.
ALTER TABLE flow_api.releases
    ADD COLUMN express boolean NOT NULL DEFAULT false,
    ADD COLUMN review_due timestamptz,
    ADD COLUMN blocked_at timestamptz;
CREATE INDEX releases_review_due ON flow_api.releases (review_due)
    WHERE review_due IS NOT NULL AND blocked_at IS NULL;
