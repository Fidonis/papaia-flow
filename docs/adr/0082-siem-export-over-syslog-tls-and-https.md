---
adr: 0082
title: SIEM export over syslog with TLS and HTTPS
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - operations
  - governance
  - security
supersedes: null
superseded_by: null
---

# ADR 0082: SIEM export over syslog with TLS and HTTPS

## Context

The requirements for the export:

- OP-73: the audit export runs from an outbox, continuously and at least
  once, to syslog (RFC 5424 over TLS), HTTPS or a directory. It is also the
  outer anchor of the governance chain (P-25, SE-60).
- OP-74: the export has a versioned, documented event schema; every exported
  event passes the schema check (B-21).
- SE-70: the export is pseudonymous by default; any relaxation is a logged
  policy change.
- T-55: a marker in the payload and a person id never appear in it.
- B-21: one hour without the target ends in a complete, ordered redelivery,
  with an alarm during the outage.

ADR 0046 already exports the chain as JSON lines into a directory
(`FLOW_SIEM_EXPORT`), with persons pseudonymised and its own position
`flow_gov.export_position`. That copy is the reference for `verify` (T-13).

Studio, in the same suite, writes syslog as RFC 5424 with octet counting over
`tcp+tls://`. The platform has no shared log transport.

## Decision

1. **Two more sinks next to the directory.** `FLOW_SIEM_TARGET` lists at most
   one sink of each kind:
   - `tcp+tls://host:port`: syslog over TLS (RFC 5425).
     - One RFC 5424 message per entry, framed by octet counting.
     - Facility 13 (log audit), severity informational.
     - APP-NAME `papaia-flow`, MSGID `governance`.
     - No structured data: Flow has no registered enterprise number.
     - The event is the MSG, as UTF-8 JSON after the BOM.
   - `https://host/path`: one `POST` per batch with body `{"events": [...]}`
     and a bearer token from `FLOW_SIEM_TOKEN_FILE` (at least 32 bytes). Any
     2xx status is the receipt.
   - Plain `udp://`, `tcp://` and `http://` are refused at start.
   - `FLOW_SIEM_CA` sets the trust anchor; it may be an intermediate CA.
   - `FLOW_SIEM_CLIENT_CERT` and `FLOW_SIEM_CLIENT_KEY` add a client
     certificate. TLS 1.2 is the minimum version.
2. **One position per sink.**
   - `flow_gov.siem_position(sink, seq)` is created by the next governance
     migration.
   - flow-control (the leader) reads the chain after the position of a sink,
     sends a batch, and moves the position only after the sink took the
     batch.
   - So every entry goes out at least once and in order. A sink that is down
     keeps its position; the next round resumes there.
   - A failing sink holds up neither the chain nor another sink. A new sink
     starts at the beginning of the chain.
3. **Schema `flow.governance.event/1`.**
   - Each event carries:
     - `seq`, `at`, `action`;
     - `object_kind`, `object`, `actor`, `detail`;
     - `hash` and `prev_hash`, so the receiver can see gaps and a rewritten
       chain.
   - The schema file is
     `packages/flow-services/src/papaia_flow_services/documents/siem-event.v1.schema.json`.
   - Every event is checked before it leaves. An event that fails is not
     sent; the error names the path, never the value.
   - The schema admits a person only as a keyed pseudonym `p-<24 hex>`, both
     as `actor` and as the `object` of a `person`. So the check also enforces
     the default of SE-70.
   - Additions that a receiver may ignore stay in version 1. A change of
     meaning is a new version.
4. **Visible backlog.**
   - flow-control serves the backlog and the age of the oldest unsent entry
     per sink (`flow_audit_export_backlog_entries{sink}`,
     `flow_audit_export_lag_seconds{sink}`).
   - The rule `FlowAuditExportBehind` alerts after 5 minutes above 60 s. This
     is the alarm of B-21.

## Relation to the federated events (ADR 0085)

Both exports read the governance chain, for different receivers:

- `flow.governance.event/1` (this ADR) goes to a SIEM. It is flat, so that
  log tools can index it, and it is not signed.
- `papaia.governance.event/v1` (ADR 0085) goes to the suite's verifier in
  the Manager. It is signed and can be checked offline.

They are kept apart on purpose: a SIEM does not verify signatures, and the
verifier needs the signed form. The federated outbox delivers to a
directory today. An HTTPS transport for it can reuse this ADR's target rules
(TLS only, token from a file) once flow-control has a route out of the
bundle (CORE-P02).

## Consequences

- No new dependency. `jsonschema` is already a dependency of flow-services.
- **At least once over syslog has a limit.** RFC 5425 has no receipt. The
  position moves once the TLS write is flushed. A receiver that crashes after
  the flush but before it stores loses the batch without Flow noticing.
  HTTPS has no such gap; an operator who needs confirmed delivery uses it.
- The directory export keeps its own line format (`seq`, `hash`,
  `prev_hash`, `entry`), because `verify` reads it (ADR 0046). The schema
  covers syslog and HTTPS.
- **Clear names are not offered.** SE-70 allows them only as a logged policy
  relaxation, and that relaxation is not built. Until it is, the export is
  pseudonymous without a switch.
- **The bundle does not wire a target.** flow-control has no route out of its
  internal networks, by design (ADR 0055). Reaching an outside SIEM needs a
  link container like `flow-idp-link`, or a platform log transport. Either
  is a decision about a new outbound path of the process that holds the
  keys, so it is left to a later decision; see the upstream proposal
  `core-p02-observability-seam.md`.
- B-21 is tested in short form only: an outage, a backlog, then a complete,
  ordered resume. The one-hour run is open.
