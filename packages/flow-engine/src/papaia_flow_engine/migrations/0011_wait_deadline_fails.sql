-- The deadline of an approval or a signal fails the waiting step, so the run
-- goes from waiting to failed and compensation applies (spec change 36,
-- ADR 0107). timed_out stays for the deadline of the run.
INSERT INTO flow_exec.transitions (source, target) VALUES ('waiting', 'failed')
ON CONFLICT DO NOTHING;
