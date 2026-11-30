---
adr: 0054
title: Retiring a workflow
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - operations
supersedes: null
superseded_by: null
---

## Context

M1 had no way to stop a workflow from being triggered short of the kill
switch: the R3 demo fired every minute until the dev stack was reset, and a
reference workflow could not be removed from a host (M1 report). Activation
moves the subscriptions of a workflow along (ADR 0034); a subscription that
leaves the workflow is deactivated, not deleted, but the consumer still
started runs for events it had accepted before.

## Decision

* `POST /workflows/{name}/retire` with a mandatory reason, CLI
  `flow workflow retire <name> --reason …`, right `set_trigger` on the
  workflow (the same cell as activation and rollback, part 3.3), executed by
  the leader as command `retire`.
* In one transaction the active deployment becomes `retired`, the active
  release `superseded`, and the governance chain gets `workflow.retired` with
  the reason (SE-60). Then every subscription of the workflow is deactivated.
* The consumer starts no run for an event of a deactivated subscription; it
  marks the event consumed and audits `skipped_inactive`. The event stays
  readable. This also covers triggers removed by a new version.
* Running runs finish; stopping them is the kill switch's job. A manual start
  finds no active deployment.
* The way back is a rollback to the retired digest (ADR 0049, AR-38 checks)
  or a new activation.

## Consequences

* An event accepted just before the retirement starts no run; the audit
  shows it.
* The M1 runbook note on R3 points to the command from M2 on.
