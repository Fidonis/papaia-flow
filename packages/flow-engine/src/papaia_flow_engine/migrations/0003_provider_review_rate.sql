-- Review rate per provider (GW-68, spec change 20, WP7).
--
-- step_states.reviewed: the step went to needs_review at least once. The flag
-- survives the operator's decision, so a resolved case still counts.

ALTER TABLE flow_exec.step_states ADD COLUMN reviewed boolean NOT NULL DEFAULT false;
