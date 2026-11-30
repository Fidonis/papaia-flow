-- A decision taken by a deputy (SE-28, ADR 0058): ``person`` holds the slot
-- (the delegator), ``deputy`` is the person who decided for them.
ALTER TABLE flow_api.release_decisions ADD COLUMN deputy text;
