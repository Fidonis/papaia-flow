-- The halt of the whole platform is mirrored into the kill switch `platform`
-- (ADR 0134). It covers every run like `global`, but has a scope of its own:
-- lifting the halt of the platform never lifts a switch Flow set itself.
CREATE OR REPLACE FUNCTION flow_exec.is_killed(
    p_folder text, p_workflow text, p_provider text, p_capability text
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM flow_exec.kill_switches k
        WHERE k.scope = 'global'
           OR k.scope = 'platform'
           OR k.scope = 'folder:' || p_folder
           OR (starts_with(k.scope, 'folder:')
               AND starts_with(p_folder, substr(k.scope, 8) || '/'))
           OR k.scope = 'workflow:' || p_workflow
           OR k.scope = 'provider:' || p_provider
           OR k.scope = 'capability:' || p_capability)
$$;

-- The check of the first migration is an unnamed column constraint; its name
-- is the one PostgreSQL derives from table and column.
ALTER TABLE flow_exec.kill_switches DROP CONSTRAINT kill_switches_scope_check;
ALTER TABLE flow_exec.kill_switches ADD CONSTRAINT kill_switches_scope_check
    CHECK (scope ~ '^(global|platform|folder:.+|workflow:.+|provider:.+|capability:.+)$');
