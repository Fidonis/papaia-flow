-- Who approves a version, as the approval rules of the installation named it
-- when the version was prepared (ADR 0218): the entries that took the place
-- of the slot `reviewer`, frozen with the version. The slot `entry:<n>` is
-- decided by a person the n-th entry names. NULL: the fixed slots.
ALTER TABLE flow_api.releases ADD COLUMN approvers jsonb;
