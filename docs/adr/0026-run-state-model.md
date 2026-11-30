---
adr: 0026
title: Run state machine as an executable model
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - engine
supersedes: null
superseded_by: null
---

## Context

AR-26 requires the state automaton of part 1.3 as an executable model with a
property test. Spike (a) and ADR 0006 added two rules for the step attempt:
the attempt mark is written right before the call, and a refused connection is
`not_sent`. Part 1.3 has no edge for cancelling a queued or waiting run and no
edge for a timeout while waiting.

## Decision

- Package `packages/flow-model`, pure Python without I/O. The execution layer
  (WP4) is bound to it by a conformance test.
- Run states and edges exactly as in part 1.3, plus three edges:
  `queued → cancelled`, `waiting → cancelled`, `waiting → timed_out`.
  The test fixes the edge set; any further change needs an ADR.
- Step attempt: claim (lease, new fence) → attempt mark (needs `flow-control`)
  → call → report under a valid fence. Waiting steps hold no lease.
- An unclear outcome of an `at_most_once` step (lost response, lease lost after
  the mark) leads to `needs_review`; `safe` and `idempotent` steps are retried.
  A refused connection is `not_sent` and retried for every repeatability and
  does not use up an attempt.
- While a run is paused (kill switch) or waits for re-authentication, leases
  are extended; results are reported after resuming.
- `needs_review` decisions are only accepted when they match the target system
  (the operator checks it): "occurred" with an effect, "not occurred" without.
- Modelling assumption: a worker that lost its lease does not start a call.
  WP4 has to enforce this (lease check when writing the attempt mark,
  heartbeat).
- Property test: own seeded generator (no third-party test library), 10,000
  sequences per CI run, 1,000,000 nightly, up to 50 events each, seed printed.
  Invariants: journal without gaps and only allowed edges, final runs never
  change, at most one effect for `at_most_once` and `idempotent` steps, no call
  after a step succeeded, no lease while waiting, `needs_review` only with an
  unclear step, and every sequence can be driven to a final state. A
  counterexample is shrunk and added to `tests/regressions.json`.

## Consequences

- The three added edges go into the specification change list.
- ADR 0107 adds `waiting → failed`: the deadline of an approval or a signal
  fails the step (spec change 36); `waiting → timed_out` remains for the run
  deadline.
- A lost-lease worker that still calls the target is outside the model; it is
  the case AR-13 covers for `at_most_once` and the idempotency key covers for
  `idempotent`.
