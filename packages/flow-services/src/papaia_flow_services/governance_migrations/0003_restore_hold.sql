-- Restore hold (SE-66, M2 WP6, ADR 0047). flow-control holds the
-- installation (no triggers, no outward effects) when the block protocol
-- outside the database knows changes the database does not; it releases
-- only on an operator's request after the reconciliation with the identity
-- provider and the audit anchor.
CREATE TABLE flow_gov.hold (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    held boolean NOT NULL DEFAULT false,
    reason text NOT NULL DEFAULT '',
    since timestamptz,
    release_requested_by text NOT NULL DEFAULT '',
    release_reason text NOT NULL DEFAULT ''
);
INSERT INTO flow_gov.hold (one) VALUES (true);
