-- Retiring a workflow (M2 WP11): its active deployment becomes `retired`;
-- no deployment of the workflow is active until one is activated again.

ALTER TABLE flow_api.deployments DROP CONSTRAINT deployments_state_check;
ALTER TABLE flow_api.deployments ADD CONSTRAINT deployments_state_check
    CHECK (state IN ('draft', 'active', 'superseded', 'retired'));
