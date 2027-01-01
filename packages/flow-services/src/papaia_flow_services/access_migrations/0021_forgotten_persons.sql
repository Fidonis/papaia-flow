-- A person whose data was erased on request (ADR 0087, amendment): while the
-- account is locked or gone, the directory keeps the id and no name, also when
-- the next reconciliation still lists the account.
ALTER TABLE flow_directory.persons ADD COLUMN forgotten_at timestamptz;
