-- No workflow moves into or out of the check folder of the smoke
-- (FLO-20-A3; ADR 0176): every deployment of a workflow lies inside it or
-- every one lies outside, whoever writes. Folders of deployments are
-- `metadata.folder` without the leading slash.
CREATE FUNCTION flow_api.check_folder_kept() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    inside boolean := NEW.folder = 'pruefordner' OR NEW.folder LIKE 'pruefordner/%';
BEGIN
    IF EXISTS (
        SELECT 1 FROM flow_api.deployments d
        WHERE d.workflow = NEW.workflow AND d.id IS DISTINCT FROM NEW.id
          AND (d.folder = 'pruefordner' OR d.folder LIKE 'pruefordner/%') <> inside
    ) THEN
        RAISE EXCEPTION 'check_folder' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER deployments_check_folder_kept BEFORE INSERT OR UPDATE OF folder, workflow
    ON flow_api.deployments
    FOR EACH ROW EXECUTE FUNCTION flow_api.check_folder_kept();
