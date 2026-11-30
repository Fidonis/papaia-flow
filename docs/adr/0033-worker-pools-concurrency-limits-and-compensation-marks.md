---
adr: 0033
title: Worker pools, concurrency limits and compensation calls with lease and mark
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - engine
  - workers
supersedes: null
superseded_by: null
---

## Context

OP-13 runs workers in pools with their own identity and step filter; B-16
requires that a pool never receives a step of another pool. GW-19 limits
concurrent steps per worker (20), workflow (10), connection (5), model (4)
and provider (10), configurable. Until WP7 only the workflow limit existed.
ADR 0029 left compensation calls without an attempt mark of their own: a
crash during a compensation call could repeat it without anybody noticing.

## Decision

- `StepPlan` gets `pool` (default `default`, `^[a-z][a-z0-9-]{0,31}$`),
  `connection` and `model`. The queue stores `pool` and `limit_keys`
  (`provider:<name>`, `connection:<name>`, `model:<name>`); migration 0005.
- `claim(worker, slots, workflow_limit, *, pool, limits, worker_limit)` only
  looks at rows of its pool. Before a lease every key of the step is counted
  under a transaction advisory lock of the key (`worker:`, `workflow:`, and
  the limit keys), as the workflow slot did before. A key another assigner is
  counting is skipped, not waited for; two assigners never deadlock and never
  exceed a limit together. `limits` overrides the defaults per kind.
- A compensation is claimed like a step: `claim_compensation(worker, pool)`
  gives one holder per run a fenced lease (`runs.comp_fence`,
  `comp_lease_until`) on the next pending compensation; `mark_compensation`
  writes a row of `compensation_marks` directly before the call;
  `heartbeat_compensation` extends the lease and answers `abort` in a killed
  scope; `report_compensation` needs the mark and a valid fence. The reaper
  frees an expired compensation lease; the mark without outcome stays.
- The next claim reports `attempt` and `unfinished` (marked, never reported
  attempts). The compensator does not repeat an `at_most_once` compensation
  after an unfinished attempt; the run ends in `compensation_failed` for an
  operator. `safe` and `idempotent` compensations are called again.
- The unfenced `compensation_result` stays for in-process tests.

## Consequences

- **Positive**: GW-19 holds across several `flow-control` assigners; a
  compensation has the same at-most-once evidence as a step.
- **Negative**: one advisory lock per key per claim round; keys are few per
  step.

## References

- Specification: OP-13, GW-19, AR-13, AR-17, B-16, P-10
- ADR 0006, ADR 0027, ADR 0029
