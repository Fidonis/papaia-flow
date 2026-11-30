---
adr: 0126
title: The deputy period is a customer setting
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - access
  - delegation
  - suite
supersedes: null
superseded_by: null
---

# ADR 0126: The deputy period is a customer setting

## Context

A delegation (SE-28, ADR 0058, ADR 0086) lasted at most 90 days (P-14),
fixed in the library, the API, the personal settings area and a database
check. Customers need longer periods (parental leave lasts up to three
years), and works agreements may want shorter ones. papaia Studio made the
period a deployment setting shared by the suite (Studio ADR-0074, proposal
FLOW-P02); when the two modules disagree, a person can name a deputy in one
module that the other refuses.

## Decision

1. **Setting.** `PAPAIA_DEPUTY_MAX_DAYS`, suite-wide, whole days, default
   `90`, bounds `1` to `1095`. Empty means unset. A value out of bounds or
   not a whole number stops flow-api at start with a message naming the
   variable; it is never clamped. Flow has no override of its own, so Studio
   and Flow started with the same environment accept and refuse the same
   periods.
2. **One check.** The access store checks the period when a delegation is
   made or renewed (`check_new`, `check_renewal`, `max_days`). A longer
   period keeps the code `delegation_too_long`; the problem carries
   `max_days`, the configured number of days.
3. **Never shortened.** Migration `0012_deputy_period_configurable` drops the
   90-day check of `0004` and keeps `until > created_at`. Entries recorded
   under a longer setting keep their end when the setting is lowered.
4. **Area.** The runtime bound `bounds.until.max_days` of the personal
   settings area is the configured value; the manifest declares the widest
   bound `1095`, which the runtime bound narrows.

## Consequences

- **Positive**: a customer can allow parental leave or restrict deputies
  without a release, and Studio and Flow agree.
- **Negative**: the database no longer guards the period itself; only the
  access store writes delegations.
- **Neutral**: the setting is per installation, not per tenant.

## Alternatives considered

- **A fixed, longer limit** — takes the decision away from the customer.
- **A Flow-only override variable** — lets the modules drift apart.

## References

- Studio ADR-0074, proposal FLOW-P02; ADR 0058, ADR 0086, ADR 0124.
- Tests: `packages/flow-access/tests/test_delegation.py`,
  `packages/flow-services/tests/test_deputy_period_setting.py` (DB),
  `packages/flow-services/tests/test_me_settings.py` (DB).
