-- Release of a link per function (FLO-58-A2, KE-30; ADR 0174). The request
-- of the first person names the functions it covers: a second, other person
-- releases exactly those. NULL while nobody asked; a request written before
-- this migration covers every function of the pending declaration.
ALTER TABLE flow_api.links
    ADD COLUMN release_requested_functions jsonb
        CHECK (release_requested_functions IS NULL
               OR jsonb_typeof(release_requested_functions) = 'array');

-- The release at install ("Freigabe bei Installation", FL-20) as
-- flow-control follows it, next to the four-eyes setting, so that the
-- settings page of flow-api shows both in force. NULL: nothing recorded,
-- shown as the default off.
ALTER TABLE flow_api.four_eyes
    ADD COLUMN release_at_install text CHECK (release_at_install IN ('on', 'off'));
