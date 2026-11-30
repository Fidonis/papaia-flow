---
adr: 0005
title: Build the engine on PostgreSQL behind an internal interface
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - engine
supersedes: null
superseded_by: null
---

# 0005. Build the engine on PostgreSQL behind an internal interface

## Context

Existing durable-execution engines, run as a separate service or embedded as a library, were evaluated and rejected for 1.0 (E1). A self-built engine with own queue tables on PostgreSQL keeps the dependency footprint small, but carries the durability risk.

## Decision

- The engine is built on PostgreSQL with `FOR UPDATE SKIP LOCKED`, leases, heartbeats and fencing tokens; assignment only in `flow-control`, workers without database access.
- The engine sits behind an internal interface (AR-03) so that a different substrate can replace it.
- Exit plan: if spike (a) fails its abort criterion, an existing durable-execution engine is re-evaluated as substrate behind that interface.

## Consequences

- **Positive**: no additional infrastructure; full control over semantics.
- **Negative**: durability and upgrade behaviour must be proven by own tests.

## Spike result (M0)

Measured in spike (a), see `docs/m0/MP-a.md` (development host, not the
reference VM). Three consecutive disturbance runs of 1,000 runs each (SIGKILL of
every process, `docker pause`, network cuts): 0 lost runs, 0 double effects.
Model test 1,000,000 sequences without counterexample. Leader takeover
≤ 11.5 s, no duplicate schedule ticks; without standby a standstill of 11.0 s.
Rolling upgrade v1 to v2 with 300 waiting runs: `needs_review` 0, longest
assignment gap 5.3 s. Throughput 40 steps/s with queue age ≤ 0.004 s. Open
points: wake-up of 100,000 waiting runs p95 4.46 s but max 8.97 s at about
111 wake-ups/s; a transaction held open for 15 min lets the queue table grow
without bound (needs `idle_in_transaction_session_timeout` and an `xmin` age
alert); the three nightly runs on the reference VM are not yet done.

Recommended status: Accepted after the three nightly runs on the reference VM
(the status stays Proposed until then).

## References

- Specification: E1; AR-01, AR-03; OS-31; M0 (a)

## Decision record

Accepted on 2026-11-16 by the client. All durability thresholds of spike (a) are met on the development host. Condition before 1.0: three nightly runs on the G0-4 reference VM; M1 adds `idle_in_transaction_session_timeout` and an alert on the oldest `xmin` age.
