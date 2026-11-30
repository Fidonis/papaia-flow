-- Links of add-ons (ADR 0115, OP-108): the `flow:` section of an add-on
-- manifest, read from the add-on directory as a proposal.
--
-- links: one row per add-on. `declaration` is what the file says now (the
-- proposal while `pending`); `approved_declaration` is what a second person
-- approved and what is in force. `state` is the state of what is in force:
-- proposed (never approved), active, suspended (by a person, or because the
-- add-on or its section is gone: `missing_since`), retired.
-- link_events: events the receiver did not hand to subscriptions. A
-- quarantined event keeps its body until it is replayed or discarded; a
-- refused one (foreign source, undeclared event) keeps none.
CREATE TABLE flow_api.links (
    addon text PRIMARY KEY CHECK (addon ~ '^[a-z][a-z0-9-]{0,52}$'),
    provider text NOT NULL UNIQUE CHECK (provider ~ '^[a-z][a-z0-9_]{0,63}$'),
    state text NOT NULL DEFAULT 'proposed'
        CHECK (state IN ('proposed', 'active', 'suspended', 'retired')),
    pending boolean NOT NULL DEFAULT true,
    addon_version text NOT NULL,
    declaration jsonb NOT NULL,
    declaration_digest text NOT NULL CHECK (declaration_digest ~ '^sha256:[0-9a-f]{64}$'),
    proposed_by text NOT NULL,
    proposed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    rejected_digest text,
    approved_version text,
    approved_declaration jsonb,
    approved_digest text CHECK (approved_digest ~ '^sha256:[0-9a-f]{64}$'),
    approved_by text,
    approved_at timestamptz,
    decision_reason text,
    suspended_by text,
    suspended_at timestamptz,
    suspended_reason text,
    missing_since timestamptz,
    retired_at timestamptz,
    secret_set_at timestamptz,
    CHECK ((state IN ('active', 'suspended')) <= (approved_declaration IS NOT NULL))
);

CREATE TABLE flow_api.link_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    addon text NOT NULL,
    event text NOT NULL CHECK (octet_length(event) <= 128),
    state text NOT NULL DEFAULT 'quarantined'
        CHECK (state IN ('quarantined', 'replay', 'replayed', 'discarded', 'refused')),
    reason text NOT NULL CHECK (octet_length(reason) <= 64),
    detail text NOT NULL DEFAULT '' CHECK (octet_length(detail) <= 1024),
    message_id text NOT NULL DEFAULT '' CHECK (octet_length(message_id) <= 256),
    body text CHECK (octet_length(body) <= 65536),
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    decided_by text,
    decided_at timestamptz,
    chained boolean NOT NULL DEFAULT false,
    CHECK ((state = 'refused') <= (body IS NULL))
);
CREATE INDEX link_events_open ON flow_api.link_events (addon, id)
    WHERE state IN ('quarantined', 'replay');
CREATE INDEX link_events_unchained ON flow_api.link_events (id)
    WHERE state = 'refused' AND NOT chained;
