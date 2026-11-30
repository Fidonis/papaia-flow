-- Separate flow-api process (M2 WP3, ADR 0044).
--
-- flow-api logs in with its own role (api_grants). It stores drafts itself;
-- an active deployment is written only by flow-control. The table owner
-- (flow-control) is not subject to these policies.
ALTER TABLE flow_api.deployments ENABLE ROW LEVEL SECURITY;
CREATE POLICY deployments_read ON flow_api.deployments FOR SELECT USING (true);
CREATE POLICY deployments_draft ON flow_api.deployments FOR INSERT
    WITH CHECK (state = 'draft');

-- Commands flow-api sends to flow-control, by command id: a repeated command
-- (the answer of the first was lost on the way back) gets the stored answer
-- instead of a second effect. flow-api has no privilege on this table.
CREATE TABLE flow_api.commands (
    id text PRIMARY KEY CHECK (id ~ '^[0-9a-f]{64}$'),
    name text NOT NULL,
    answer jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX commands_by_age ON flow_api.commands (created_at);
