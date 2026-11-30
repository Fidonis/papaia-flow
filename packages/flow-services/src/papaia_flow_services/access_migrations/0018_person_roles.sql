-- Roles of a person in the directory (FL-16, FLO-30; addendum to ADR 0077).
--
-- With the bundled identity provider (directory source ``idp``) the
-- reconciliation records the realm roles of every person next to the groups,
-- so an approval for a role reaches the persons of the role and a role removed
-- at the provider acts on the next request. NULL: this directory records no
-- roles (SCIM pushes users and groups only); the signed token names them.
-- Written by flow-control only; flow-api reads it through its existing SELECT
-- grant on the table.
ALTER TABLE flow_directory.persons
    ADD COLUMN roles text[] CHECK (
        roles IS NULL OR cardinality(roles) <= 64
    );
