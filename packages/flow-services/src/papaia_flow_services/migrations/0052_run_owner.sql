-- The owner a workflow in mode 'owner' runs as (ADR 0214): the submitter of
-- the release that made the deployment active, fixed at activation and read
-- for every start; empty for every other mode.
ALTER TABLE flow_api.deployments
    ADD COLUMN run_owner text NOT NULL DEFAULT ''
        CHECK (length(run_owner) <= 255 AND run_owner !~ '^svc-flow-');
