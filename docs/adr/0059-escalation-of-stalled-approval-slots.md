---
adr: 0059
title: Escalation of stalled approval slots
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - governance
  - releases
supersedes: null
superseded_by: null
---

# ADR 0059: Escalation of stalled approval slots

## Context

ADR 0058 lets a designated data owner or data protection officer name a
deputy (SE-28). When nobody holds the slot in practice, a submitted release
waits without anyone being told. Flow has no notification channel in M2.

## Decision

- An open slot of a submitted release is **escalated** when the release is
  older than `FLOW_RELEASE_ESCALATION_DAYS` working days (default 3, allowed
  1 to 30; flow-control refuses to start on anything else) and no holder of
  the slot has an active deputy for the folder and environment. Working days
  use the holidays of the installation (`FLOW_HOLIDAYS`).
- The reviewer slot has no designated holder (any reviewer of the folder may
  decide), so it is always escalated when open after the period.
- Each slot is escalated **once**: a row in `flow_api.release_escalations`
  and the entry `release.escalated` in the governance chain, in one
  transaction. flow-control checks in its purge cycle.
- The escalation is a **due item for flow-admin**: `flow release list
  --overdue` (`GET /releases?overdue=true`) lists submitted releases with an
  escalated slot together with express releases past their data owner
  review (P-23). Every release names its escalated slots in `escalations`.
- An escalation decides nothing and grants nothing; the slot is still taken
  only by a person allowed to take it.
- Delivery to flow-admin over a notification channel comes with the
  notifications of M3/M4. Acting on behalf of someone beyond release
  decisions comes with the task list of M3 (`docs/m3/client-input.md`).

## Consequences

- A stalled release becomes visible without a mail system.
- The list of due items is read by polling until notifications exist.
