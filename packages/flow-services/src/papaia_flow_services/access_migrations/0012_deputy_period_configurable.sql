-- The deputy period is a customer setting (PAPAIA_DEPUTY_MAX_DAYS, ADR 0126):
-- the access store checks it when a delegation is made or renewed. A fixed
-- number in the database would duplicate the setting, so the 90-day check of
-- 0004 goes; the end still lies after the start. Recorded entries keep their
-- end: a lowered setting never shortens them.
DO $$
DECLARE
    name text;
BEGIN
    FOR name IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'flow_access.delegations'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%90 days%'
    LOOP
        EXECUTE format('ALTER TABLE flow_access.delegations DROP CONSTRAINT %I', name);
    END LOOP;
END
$$;
ALTER TABLE flow_access.delegations
    ADD CONSTRAINT delegations_until_after_start CHECK (until > created_at);
