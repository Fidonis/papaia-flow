---
adr: 0062
title: Recertification as a campaign with a lock after the grace period
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - access
  - governance
supersedes: null
superseded_by: null
---

# ADR 0062: Recertification as a campaign

## Context

SE-29 asks for a recertification campaign over bindings, roles of service
identities (with the person responsible for the source), rights of use of
connections, delegations and break-glass holders. P-16 sets the cadence:
12 months for levels G/T, 6 months for H/K, a grace of 30 days, then a lock
of changes and activations. T-21: an unconfirmed recertification leads to
the lock.

## Decision

1. **Items** are the active bindings (persons, groups, service identities),
   rights of use and delegations. Each is due 12 months after its creation
   or last confirmation. The period is 6 months when an active release of
   level H or K lies in its folder or below. A right of use belongs to the
   root.
2. **States**:

   | State | When |
   |---|---|
   | `ok` | not due yet |
   | `due` | due within 30 days |
   | `grace` | past due, within 30 days |
   | `overdue` | grace passed |

   The states are computed on read; nothing is stored but the last
   confirmation.
3. **Lock (T-21).** An overdue item locks, in its folder and below:
   * new drafts (flow-api);
   * submissions, activations, promotions and rollbacks (flow-control).
   The answer is `FLOW-ACCESS-RECERT-OVERDUE` (409). Revoking or confirming
   the item lifts the lock. Runs of active versions continue; the lock
   stops changes, not operation.
4. **Campaign.** `flow access recert start` (flow-admin) lists the items in
   `due`, `grace` and `overdue` and records `recertification.started` in the
   chain. `flow access recert list` is open to auditors.
5. **Confirmation.** `flow access recert confirm <kind> <ref>` is allowed to
   whoever manages the bindings of the item's folder. It is recorded as
   `recertification.confirmed`, with the earlier state.
   * Nobody confirms an item that names themselves (as subject or as
     delegator).
   * A service identity needs a note naming the person responsible for its
     source.
6. **Break-glass holders** are realm roles of the IdP. Flow does not hold
   them, so their recertification belongs to the IdP campaign of the
   installation. Flow's own record of activations (ADR 0060) is the
   evidence for that campaign.

## Consequences

* Installations that upgrade start the clock at the creation date of their
  rights, so long-standing rights can be due or overdue at once. A campaign
  right after the upgrade shows them.
* Notifications about due items come with the notification service (M3/M4).
