-- The check folder of the smoke (FLO-20-A3, FL-46; ADR 0176). The smoke
-- keeps its objects in one marked folder below the root, the „Prüfordner“,
-- which the library hides. It exists exactly once, at a fixed path, and is
-- never renamed, moved, deleted, shared, bound or the parent of a folder.
ALTER TABLE flow_access.folders
    ADD COLUMN kind text NOT NULL DEFAULT 'regular' CHECK (kind IN ('regular', 'check')),
    -- The check folder lies at its path, and nothing else lies there or below.
    ADD CONSTRAINT folders_check_path CHECK (
        (kind = 'check') = (path = '/pruefordner' OR path LIKE '/pruefordner/%')
    ),
    ADD CONSTRAINT folders_check_top CHECK (kind <> 'check' OR path = '/pruefordner');
CREATE UNIQUE INDEX folders_one_check ON flow_access.folders (kind) WHERE kind = 'check';
INSERT INTO flow_access.folders (path, parent, created_by, kind)
    VALUES ('/pruefordner', '/', 'system', 'check');

CREATE FUNCTION flow_access.check_folder_fixed() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.kind = 'check' THEN
            RAISE EXCEPTION 'check_folder' USING ERRCODE = '23514';
        END IF;
        RETURN OLD;
    END IF;
    IF (OLD.kind = 'check' OR NEW.kind = 'check')
        AND (NEW.path, NEW.parent, NEW.kind) IS DISTINCT FROM (OLD.path, OLD.parent, OLD.kind)
    THEN
        RAISE EXCEPTION 'check_folder' USING ERRCODE = '23514';
    END IF;
    IF NEW.parent = '/pruefordner' THEN
        RAISE EXCEPTION 'check_folder' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER folders_check_fixed BEFORE UPDATE OR DELETE ON flow_access.folders
    FOR EACH ROW EXECUTE FUNCTION flow_access.check_folder_fixed();

-- Rights in the check folder come from the check grant only: no binding,
-- share, designation or delegation names it.
CREATE FUNCTION flow_access.no_right_in_check_folder() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.folder = '/pruefordner' OR NEW.folder LIKE '/pruefordner/%' THEN
        RAISE EXCEPTION 'check_folder' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER bindings_not_in_check_folder BEFORE INSERT OR UPDATE OF folder
    ON flow_access.bindings
    FOR EACH ROW EXECUTE FUNCTION flow_access.no_right_in_check_folder();
CREATE TRIGGER shares_not_in_check_folder BEFORE INSERT OR UPDATE OF folder
    ON flow_access.shares
    FOR EACH ROW EXECUTE FUNCTION flow_access.no_right_in_check_folder();
CREATE TRIGGER designations_not_in_check_folder BEFORE INSERT OR UPDATE OF folder
    ON flow_access.designations
    FOR EACH ROW EXECUTE FUNCTION flow_access.no_right_in_check_folder();
CREATE TRIGGER delegations_not_in_check_folder BEFORE INSERT OR UPDATE OF folder
    ON flow_access.delegations
    FOR EACH ROW EXECUTE FUNCTION flow_access.no_right_in_check_folder();

-- The check grant: a person or an IdP group may build, submit, approve and
-- run in the check folder, in one environment, and nowhere else. Revoked
-- grants stay as history.
CREATE TABLE flow_access.check_grants (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('group', 'person')),
    subject text NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 255),
    environment text NOT NULL CHECK (environment IN ('prod', 'dev', 'test')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_by text,
    revoked_at timestamptz,
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE UNIQUE INDEX check_grants_active ON flow_access.check_grants (kind, subject, environment)
    WHERE revoked_at IS NULL;

-- The check persons and check accounts of the smoke carry the IdP group
-- /flow-check and nothing else (check_identity.py, 0016_check_persons.sql);
-- that group holds the check grant in every environment. Nobody else carries
-- the group, so the grant reaches the check persons only.
INSERT INTO flow_access.check_grants (kind, subject, environment, created_by)
    SELECT 'group', '/flow-check', e, 'system' FROM unnest(ARRAY['prod', 'dev', 'test']) AS e;
