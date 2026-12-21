-- Own templates of the installation (ADR 0189): the signed bundle of the
-- active version of a workflow, kept under a title for every author. The
-- bundle is never handed out again; a draft is made from its root
-- definition without test data.
CREATE TABLE flow_api.templates (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    description text NOT NULL DEFAULT '' CHECK (length(description) <= 500),
    folder text NOT NULL,
    workflow text NOT NULL,
    version text NOT NULL,
    saved_by text NOT NULL,
    bundle text NOT NULL,
    bundle_digest text NOT NULL UNIQUE CHECK (bundle_digest ~ '^sha256:[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
