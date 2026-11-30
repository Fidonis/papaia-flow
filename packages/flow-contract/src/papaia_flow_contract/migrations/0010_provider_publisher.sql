-- The publisher of a provider image and the declared image digest
-- (SE-96 a, OP-102, T-70; ADR 0100).
--
-- A registration may name its publisher: the image repository and the keys
-- that sign its images. Like manifest, endpoint and trust, the publisher is
-- approved by a second person; a pending registration does not change the
-- approved one. A maintenance change (only the image digest and the build
-- fields of the manifest differ) is accepted by one administrator when the
-- new image is signed by the approved publisher.

ALTER TABLE flow_providers.providers
    ADD COLUMN publisher jsonb,
    ADD COLUMN image_digest text CHECK (image_digest ~ '^sha256:[0-9a-f]{64}$'),
    ADD COLUMN approved_publisher jsonb,
    ADD COLUMN approved_image_digest text
        CHECK (approved_image_digest ~ '^sha256:[0-9a-f]{64}$');
