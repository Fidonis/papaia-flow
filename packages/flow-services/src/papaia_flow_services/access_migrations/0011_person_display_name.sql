-- Display name of a person (ADR 0061, ADR 0124): what the settings area shows
-- when a person names a deputy, instead of a login or a mail address. Written
-- by flow-control from the source of the directory (SCIM displayName or name,
-- given and family name of the IdP); NULL when the source names none. flow-api
-- reads it through its existing SELECT grant on the table.
ALTER TABLE flow_directory.persons
    ADD COLUMN display_name text CHECK (octet_length(display_name) BETWEEN 1 AND 255);
