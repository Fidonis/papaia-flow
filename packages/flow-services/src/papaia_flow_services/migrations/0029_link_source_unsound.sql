-- Links from the platform catalog (ADR 0136, rule 5): `source_unsound` is
-- why the catalog entry of the link has no declaration at present (a second
-- entry of the same link name, a schema that refers outside itself, a name
-- no link can carry, ...); NULL: the source declares the link, or no catalog
-- names it. While it is set no action of the approved declaration gets a
-- call or is offered. flow-control sets it in the pass that finds the entry
-- and clears it in the pass that finds a declaration again.
ALTER TABLE flow_api.links
    ADD COLUMN source_unsound text CHECK (octet_length(source_unsound) BETWEEN 1 AND 64);
