-- The display name of a folder (ADR 0210). The path stays the key that
-- rights, releases, connections and the governance chain name; renaming a
-- folder in the console changes this title only. NULL: the console shows
-- the last segment of the path. Idempotent: a test stack ran this file
-- once as 0019, before 0019 went to the release 0.2.0.
ALTER TABLE flow_access.folders
    ADD COLUMN IF NOT EXISTS title text CHECK (title IS NULL OR char_length(title) BETWEEN 1 AND 80);

-- Folders a stored workflow names but which have no row (drafts saved
-- before the existence check of ADR 0210): each gets its row, parents
-- first, so the folder can be listed, chosen and bound. Paths outside the
-- model of the tree (deeper than 4, other characters) and the check folder
-- are left alone. flow_api may not exist yet on a fresh installation.
DO $$
DECLARE
    folder text;
    parts text[];
    i int;
    node text;
BEGIN
    IF to_regclass('flow_api.deployments') IS NULL THEN
        RETURN;
    END IF;
    FOR folder IN EXECUTE
        'SELECT DISTINCT folder FROM flow_api.deployments'
        ' WHERE folder ~ ''^[a-z][a-z0-9-]{0,62}(/[a-z][a-z0-9-]{0,62}){0,3}$'''
        ' AND folder <> ''pruefordner'' AND folder NOT LIKE ''pruefordner/%'''
        ' ORDER BY folder'
    LOOP
        parts := string_to_array(folder, '/');
        FOR i IN 1 .. array_length(parts, 1) LOOP
            node := '/' || array_to_string(parts[1:i], '/');
            INSERT INTO flow_access.folders (path, parent, created_by)
                VALUES (
                    node,
                    CASE WHEN i = 1 THEN '/' ELSE '/' || array_to_string(parts[1:i - 1], '/') END,
                    'migration'
                )
                ON CONFLICT (path) DO NOTHING;
        END LOOP;
    END LOOP;
END
$$;
