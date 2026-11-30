-- The approved registration of a provider kept apart from a pending one
-- (T-40, SE-96 b, ADR 0066).
--
-- A new registration of an accepted provider is 'proposed' until a second
-- person decides. Until then Flow keeps calling the provider with the
-- approved manifest, endpoint and trust level; a step whose capability the
-- proposal changes halts with 'unapproved', unchanged capabilities go on.
-- A provider that was never approved has no approved registration.

ALTER TABLE flow_providers.providers
    ADD COLUMN approved_manifest jsonb,
    ADD COLUMN approved_endpoint text,
    ADD COLUMN approved_trust text;

UPDATE flow_providers.providers
    SET approved_manifest = manifest, approved_endpoint = endpoint, approved_trust = trust
    WHERE state = 'accepted';
