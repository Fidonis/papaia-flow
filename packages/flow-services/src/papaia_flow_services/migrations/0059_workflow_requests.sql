-- Requests for workflows (issue 290, ADR 0235): a person asks for a workflow,
-- the people who build workflows accept it, decline it with a reason or link
-- the workflow that answers it. Written by flow-control only; flow-api reads.
-- The texts stay here, the governance chain keeps ids and states.
CREATE TABLE flow_api.workflow_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    description text NOT NULL DEFAULT '' CHECK (char_length(description) <= 4000),
    app_ref text CHECK (app_ref ~ '^[A-Za-z0-9._:-]{1,128}$'),
    -- The module that submitted it ("Studio / <App>"); NULL: Flow itself.
    origin text CHECK (char_length(origin) <= 120),
    requested_by text NOT NULL,
    state text NOT NULL DEFAULT 'open'
        CHECK (state IN ('open', 'accepted', 'declined', 'done')),
    reason text CHECK (char_length(reason) <= 500),
    workflow text,
    decided_by text,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (state <> 'declined' OR reason IS NOT NULL),
    CHECK (state <> 'done' OR workflow IS NOT NULL),
    CHECK ((state = 'open') = (decided_at IS NULL))
);

CREATE INDEX workflow_requests_person ON flow_api.workflow_requests (requested_by, id);
CREATE INDEX workflow_requests_state ON flow_api.workflow_requests (state, id);
