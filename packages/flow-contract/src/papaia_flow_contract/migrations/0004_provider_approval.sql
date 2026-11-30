-- Approval of registered providers (M2 WP8, rights matrix row "approve
-- provider registration": flow-reviewer, ADR 0050).
--
-- A provider registered over the API is 'proposed' until a reviewer who is
-- not the registering person approves ('accepted') or rejects ('rejected')
-- it. Every registration over the API, also of a known name, starts again at
-- 'proposed': endpoint, trust and manifest are approved together. Providers
-- shipped with the installation are registered by flow-control at start and
-- are accepted with the installation.

ALTER TABLE flow_providers.providers DROP CONSTRAINT providers_state_check;
ALTER TABLE flow_providers.providers
    ADD CONSTRAINT providers_state_check
        CHECK (state IN ('proposed', 'accepted', 'suspended', 'rejected')),
    ADD COLUMN registered_by text NOT NULL DEFAULT '',
    ADD COLUMN decided_by text,
    ADD COLUMN decided_at timestamptz,
    ADD COLUMN decision_reason text CHECK (char_length(decision_reason) <= 2000);
