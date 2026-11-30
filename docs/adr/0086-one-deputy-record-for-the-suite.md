---
adr: 0086
title: One deputy record for the suite, 90 days, renewable
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - m4
  - identity
  - access
  - suite
supersedes: null
superseded_by: null
---

# ADR 0086: One deputy record for the suite, 90 days, renewable

## Context

Flow lets a person name a deputy for at most 90 days (ADR 0058); Studio
allows 180 days (`papaia-studio`, `api/deputies.py`, `_MAX_PERIOD`; review
panel finding 11). A person absent for a while therefore needs two deputy
entries with two different limits, and nobody sees both.

The spec decides the limit: SE-28 asks for a deputy "limited in time (P-14)",
and P-14 is "≤ 90 days". The review panel recommended "the suite uses 90
days, renewable, with one record" (conflict 8, roadmap item 17); the client
accepted it on 2026-11-18. C1 keeps each product's governance in its own
chain; C6 makes Studio the place for the shared inbox, deputies and
catalogue.

## Decision

- **Limit**: a deputy period is at most **90 days** in every product (P-14).
  Studio's 180 days are reduced to 90 (proposal STUDIO-P04).
- **Renewable**: a renewal ends the active record and names the same deputy
  for the same scope for at most 90 days from the renewal. The same people
  who may name a deputy may renew (in Flow: the delegator, or flow-admin for
  a designated person), checked against the delegator's rights of the day of
  the renewal. The deputy never renews: that would extend their own reach.
  An ended or expired record is not renewed; a new one is named, so a lapse
  stays visible. In Flow: `POST /access/delegations/{id}/renew`,
  `flow access renew-delegation`, rule `check_renewal`, column `renews`,
  chain entry `delegation.renewed`.
- **One record format**: `papaia.deputy/v1` (principal, deputy, scope,
  valid until, state `named`/`renewed`/`ended`, the record it renews),
  specified in `docs/federation/governance-events-v1.md` section 9. Every
  chain entry about a deputy carries it in the federated event (ADR 0085).
  Flow's `delegation.created`, `delegation.renewed` and `delegation.ended`
  entries now name delegator, deputy, environment and end, so the record can
  be built from the entry alone.
- **One place to see it**: the Manager receives the federated events of all
  products and shows one deputy view per person (MANAGER-P01). Each product
  keeps enforcing its own records, as C1 keeps each product's governance in
  its own chain.

## Consequences

- **Positive**: one limit and one renewal rule across the suite, taken from
  the spec; a long absence is covered by renewals that each leave an entry;
  the Manager shows all deputies of a person in one view.
- **Negative**: a person still names a deputy in each product they act in.
  Naming once in Studio for the whole suite (C6) needs a read of Studio's
  records by Flow and a scope that covers Flow's folders; that is the second
  step of STUDIO-P04 and is open.
- **Negative**: delegations ended by the leaver process (SE-26,
  `directory._lock_effects`) end without an entry of their own; the record
  then shows `named` until its end date. Covered by the leaver's own chain
  entry today; an `ended` record per delegation follows with the leaver
  rework.
- **Neutral**: records written before this change lack the environment and
  carry no `deputy` in their event.

## Alternatives considered

- **Keep 180 days in Studio**: contradicts P-14.
- **Renewal by extending `until` in place**: loses the history of who
  extended when; the table's constraint (`until <= created_at + 90 days`)
  also keeps a record from growing beyond one period.
- **Flow reads Studio's deputies now**: Studio's records name approver roles,
  not Flow folders, and Studio offers no read for a service. Deferred to
  STUDIO-P04 step 2 rather than mapping roles to folders by guess.

## Amendment (20.11.2026): the period is a setting

The fixed limit of 90 days became the customer setting
`PAPAIA_DEPUTY_MAX_DAYS` (suite-wide, 1 to 1095 days, default 90), shared
with papaia Studio; the database check of 90 days was dropped and recorded
entries keep their end (ADR 0126). Where this record says "90 days", read
"the deputy period of the installation".

## References

- ADR 0058 (delegation), ADR 0085 (federated events)
- `docs/m3/review-panel.md`: finding 11, conflict 8, roadmap item 17, C1, C6
- Spec: SE-28, P-14, T-20
