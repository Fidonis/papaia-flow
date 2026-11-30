-- Release of a link with four eyes (E-18, FL-20; ADR 0141): the first
-- person who asked to release the pending declaration, bound to its digest.
-- A second, other person releases it; a new proposal, a rejection and the
-- release itself clear the request. NULL: nobody asked.
ALTER TABLE flow_api.links
    ADD COLUMN release_requested_by text
        CHECK (octet_length(release_requested_by) BETWEEN 1 AND 256),
    ADD COLUMN release_requested_digest text
        CHECK (release_requested_digest ~ '^sha256:[0-9a-f]{64}$'),
    ADD COLUMN release_requested_at timestamptz,
    ADD CONSTRAINT links_release_request_whole CHECK (
        (release_requested_by IS NULL) = (release_requested_digest IS NULL)
        AND (release_requested_by IS NULL) = (release_requested_at IS NULL)
    );
