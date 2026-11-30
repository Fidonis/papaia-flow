-- Settings of a workflow per installation (ADR 0117).
--
-- workflow_settings: the values an installation sets for the settings a
-- definition declares, by workflow and version. A version takes effect only
-- after a second person approved it (four eyes, like lookup tables): a value
-- can steer a workflow without a release.
CREATE TABLE flow_api.workflow_settings (
    workflow text NOT NULL CHECK (octet_length(workflow) BETWEEN 1 AND 200),
    version integer NOT NULL CHECK (version >= 1),
    settings jsonb NOT NULL CHECK (jsonb_typeof(settings) = 'object'),
    state text NOT NULL DEFAULT 'proposed'
        CHECK (state IN ('proposed', 'approved', 'rejected', 'superseded')),
    proposed_by text NOT NULL,
    proposed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    decided_by text,
    decided_at timestamptz,
    reason text,
    PRIMARY KEY (workflow, version),
    CHECK ((state = 'proposed') = (decided_by IS NULL)),
    CHECK (decided_by IS NULL OR decided_by <> proposed_by)
);
CREATE UNIQUE INDEX workflow_settings_one_approved
    ON flow_api.workflow_settings (workflow) WHERE state = 'approved';
CREATE UNIQUE INDEX workflow_settings_one_proposed
    ON flow_api.workflow_settings (workflow) WHERE state = 'proposed';

-- run_settings: the values a run is pinned to, written once by flow-control
-- at the first plan decision of the run. version 0: only the defaults of the
-- definition were in force.
CREATE TABLE flow_api.run_settings (
    run_id bigint PRIMARY KEY,
    workflow text NOT NULL,
    version integer NOT NULL CHECK (version >= 0),
    settings jsonb NOT NULL CHECK (jsonb_typeof(settings) = 'object'),
    pinned_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
