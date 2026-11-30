-- Positions of the SIEM export per sink (OP-73, ADR 0082).
--
-- Each sink (syslog over TLS, HTTPS) has its own position in the governance
-- chain, so one receiver that is down does not hold up another. A position
-- moves only after the sink has taken the entries (at least once); a new
-- sink starts at the beginning of the chain. The file export keeps
-- flow_gov.export_position.
CREATE TABLE flow_gov.siem_position (
    sink text PRIMARY KEY CHECK (sink IN ('syslog', 'https')),
    seq bigint NOT NULL DEFAULT 0 CHECK (seq >= 0)
);
