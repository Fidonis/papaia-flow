---
adr: 0067
title: Approval evidence pseudonymised after the retention duty
status: Accepted
date: 2026-11-17
deciders:
  - WilhelmSebastian
tags:
  - releases
  - privacy
  - governance
supersedes: null
superseded_by: null
---

# ADR 0067: Approval evidence pseudonymised after the retention duty

## Context

SE-57: "Die Person steht im Klartext, solange der Kunde dafür eine
Aufbewahrungspflicht hinterlegt hat; danach wird der Nachweis
pseudonymisiert." GW-33 keeps the evidence 10 years (range 1 to 10), within
the maximum of P-21 (30 years). ADR 0048 made the evidence append-only: every
update and delete was refused, so neither pseudonymisation nor the end of
the retention could happen.

## Decision

1. Two settings of flow-control, refused at start when out of range:
   * `FLOW_EVIDENCE_YEARS`: retention of the evidence (GW-33), 1 to 10,
     default 10.
   * `FLOW_EVIDENCE_PLAIN_YEARS`: the retention duty for the person in plain
     text that the installation registers, 0 to `FLOW_EVIDENCE_YEARS`.
     Default 0: without a registered duty the person is pseudonymised at the
     next sweep (data minimisation by default, DSGVO Art. 25). An installation
     with a duty (for example ten years of commercial law) sets it.
2. With the hourly purge flow-control replaces `person` and `deputy` of every
   row older than the duty by the keyed pseudonym of SE-61 (the key stays in
   flow-control) and sets `pseudonymised_at`; rows older than the retention
   are deleted. Each sweep that changes something writes one governance
   entry `evidence.retention` with the counts.
3. The table enforces this itself: an update is allowed once, only from plain
   text to the pseudonym form (`p-` and 24 hex digits), with
   `pseudonymised_at` set and every other column unchanged. A delete is
   allowed only for rows older than the retention flow-control names in the
   transaction (`flow_gov.evidence_years`, 1 to 30). `TRUNCATE` and every
   other change stay refused (T-60).
4. The evidence shows `pseudonymised_at`. Pseudonyms are stable per key: two
   decisions of the same person carry the same pseudonym, so separation of
   duties stays visible in the evidence.

## Consequences

* The person in the evidence follows SE-57 and P-21.
* Other copies of the person are not covered: the slot decisions in
  `flow_api.release_decisions`, submitter and authors of a release, and the
  actor in the body of the governance chain (hashed, so it cannot change;
  its SIEM export is already pseudonymised). They are open for the
  retention concept of M4 (data protection documentation).
* A database owner can still change the table by dropping the trigger; that
  is threat actor A5 and is covered by the governance chain and its anchor.
