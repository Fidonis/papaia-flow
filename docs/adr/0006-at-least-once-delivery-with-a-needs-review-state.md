---
adr: 0006
title: At-least-once delivery with a needs_review state
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - engine
  - semantics
supersedes: null
superseded_by: null
---

# 0006. At-least-once delivery with a needs_review state

## Context

Exactly-once side effects cannot be guaranteed across process crashes. Steps declare an effect class (`safe`, `idempotent`, `at_most_once`).

## Decision

- Delivery is at least once. `safe` and `idempotent` steps are retried; `idempotent` steps carry an idempotency key.
- An `at_most_once` step whose outcome is unclear after a crash is not retried; the run enters `needs_review` for a human decision.

## Consequences

- **Positive**: no silent duplicates for non-idempotent targets.
- **Negative**: human work for unclear outcomes; the rate is monitored (GW-68).

## Spike result (M0)

Measured in spike (a), see `docs/m0/MP-a.md`. 0 double effects for
`idempotent` and `at_most_once` steps in all runs; `needs_review` in the three
disturbance runs 1, 2 and 1 against 1, 2 and 1 kills that hit a running
`at_most_once` step. The criterion held only with two rules found in the
spike: the attempt marker is written right before the call (worker announces
the start), not at claim time; and a refused connection to the target
(`not_sent`) is retried, not treated as unclear. Both rules belong in this
decision.

Recommended status: Accepted with the two rules above (the status stays
Proposed until the decision).

## References

- Specification: E1; OP-90, OP-91; AR-13; M0 (a)

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
