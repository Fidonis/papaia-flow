---
adr: 0065
title: Host command for an IdP outage, pause and lock only
status: Accepted
date: 2026-11-17
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - operations
supersedes: null
superseded_by: null
---

# ADR 0065: Host command for an IdP outage

## Context

SE-27: "Der Host-Befehl für den IdP-Ausfall kann pausieren und sperren,
nicht exportieren." Without the IdP nobody signs in, so neither break-glass
(ADR 0060) nor a lock in the IdP (ADR 0061) is available. OP-78 asks for a
runbook "IdP-Ausfall und Break-Glass".

## Decision

1. **`flow-outage`** runs on the host with the database connection of
   flow-control (`FLOW_DSN`), like `flow-restore` (ADR 0047). It has two
   subcommands and requires `--actor` and `--reason` for both:
   * `pause`: the global kill switch. Every running or waiting run pauses,
     and no new step starts.
   * `lock <person_id>`: the person is refused on the next request
     (`FLOW-API-UNAUTHENTICATED`, `person_locked`), with or without a
     directory.
   There is no subcommand to resume, unlock, read or export.
2. **Request, then apply.**
   * The command writes a row to `flow_directory.host_actions`. A lock
     acts on the next request at once, because flow-api reads these rows.
   * flow-control applies each row once in its next round: the global switch
     with the actor `host:<actor>`, or the lock effects of ADR 0061 (tokens
     in custody dropped, delegations to the person and break-glass ended,
     hand-over and rotation tasks).
   * Both end up in the governance chain (`outage.paused`, `outage.locked`)
     and so in the SIEM export.
3. **Back to normal over the API.**
   * The global switch is released only under break-glass (ADR 0060).
   * A host lock is lifted by flow-admin (`flow access lift-lock <id>
     --reason`, chain entry `outage.lock_lifted`). The IdP reconciliation
     does not lift it.

## Consequences

* Whoever has the database credentials of flow-control on the host can
  pause and lock. That person can already do more (A5 in the threat model);
  the command adds no capability beyond the two actions, and the chain shows
  each use.
* Runbook: `docs/operations/idp-outage.md`.
