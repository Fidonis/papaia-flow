-- Notifications of a run continued at its failed step (ADR 0113, ADR 0116).
--
-- origin_run: the first attempt of the chain the run belongs to, NULL for a
-- run that continues none. The message of a step is keyed on the first
-- attempt, and the cap of messages per run counts the chain together, so a
-- step that runs again in a continued run records no second message.
ALTER TABLE flow_api.notifications ADD COLUMN origin_run bigint;
CREATE INDEX notifications_origin ON flow_api.notifications (origin_run)
    WHERE origin_run IS NOT NULL;
