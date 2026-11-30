-- Approval evidence names the deputy who decided for the holder of the slot
-- ("X for Y", SE-28; ADR 0058).
ALTER TABLE flow_gov.approval_evidence ADD COLUMN deputy text;
