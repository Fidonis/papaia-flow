-- Folders form a tree (part 3.3, ADR 0042): a kill switch on a folder also
-- holds for every folder below it (SE-62). `starts_with` instead of LIKE, so
-- no character of a folder name acts as a wildcard.
CREATE OR REPLACE FUNCTION flow_exec.is_killed(
    p_folder text, p_workflow text, p_provider text, p_capability text
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM flow_exec.kill_switches k
        WHERE k.scope = 'global'
           OR k.scope = 'folder:' || p_folder
           OR (starts_with(k.scope, 'folder:')
               AND starts_with(p_folder, substr(k.scope, 8) || '/'))
           OR k.scope = 'workflow:' || p_workflow
           OR k.scope = 'provider:' || p_provider
           OR k.scope = 'capability:' || p_capability)
$$;
