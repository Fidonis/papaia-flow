-- Check persons of the smoke test (FLO-20, BE-33). The bundled smoke test
-- creates two persons in the realm group flow-check and removes them at its
-- end; the reconciliation never adds them to flow_directory.persons, so the
-- persons of Flow count the same before and after. It lists them here, so
-- the access check knows them and gives them the check grant only; a check
-- person the identity provider no longer lists is deleted with the next
-- reconciliation. Written only by flow-control.
CREATE TABLE flow_directory.check_persons (
    person_id text PRIMARY KEY CHECK (octet_length(person_id) BETWEEN 1 AND 255),
    user_name text NOT NULL CHECK (octet_length(user_name) BETWEEN 1 AND 255),
    seen_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON flow_directory.check_persons FROM PUBLIC;
