---
adr: 0027
title: Execution layer on PostgreSQL
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - engine
  - operations
supersedes: null
superseded_by: null
---

## Context

ADR 0004 to 0006 choose PostgreSQL as the only queue, `SKIP LOCKED` with lease
and fence, and the attempt mark right before the call. ADR 0026 fixes the run
state machine as an executable model. WP4 builds the queue and execution layer
and binds it to that model. Spike (a) and spec change 4 ask for protection
against long open transactions.

## Decision

- Package `packages/flow-engine` (`papaia_flow_engine`), asyncpg. The schema
  `flow_exec` is private to the package; an architecture test fails when any
  other source file names it (AR-03). Migrations are plain numbered SQL files
  with a checksum table `public.flow_exec_migrations`.
- Every operation is one transaction that first reads the leadership epoch
  under `FOR SHARE`; a mismatch raises `NotLeaderError` (OP-116). The leader
  holds a session advisory lock on a dedicated connection and raises the epoch
  when it takes over. Every journal row carries the epoch.
- The database enforces AR-04: a trigger rejects transitions outside the edge
  table (`FX002`), changes of finished runs (`FX001`), changes of the run
  identity including the deployment digest (`FX003`) and state changes without
  a cause (`FX004`); the journal row is written by the same statement.
- The hot table `flow_exec.queue` has no foreign keys, fillfactor 70 and its
  own autovacuum settings; the journal is partitioned by month and old
  partitions are dropped, not deleted (OP-10).
- Assignment: one candidate per folder before any folder gets a second
  (AR-18); rows are locked one at a time with `SKIP LOCKED`, so rows not reached
  stay free for a concurrent assigner. Concurrency per workflow (GW-19) is
  counted under a transaction advisory lock that is only tried, never waited
  for. Waiting steps are entered without a lease (AR-16).
- **No attempt mark while a kill switch pauses the run.** The model of
  ADR 0026 allowed it; P-10 requires that no new call starts. `mark` raises
  `DeferredError`; the claim keeps its lease and is marked after the switch
  is released. The model was changed accordingly (spec change 16).
- A pause or an expired token keeps a running lease (the reaper extends it);
  the worker's heartbeat returns `abort` while the run is paused or after the
  step deadline (GW-21).
- A freeze of `flow-control` is detected as a gap between two ticks of its loop
  and added to every lease before the reaper runs (OP-92).
- Wake-up: `NOTIFY flow_exec_ready` when a row becomes ready; the loop also
  polls at most every second (GW-44) and reconnects the listener.
- Hygiene: every session sets `idle_in_transaction_session_timeout` (default
  60 s) and TCP keepalives. `metrics()` reports the age of the oldest `xmin`
  (sessions, replication slots, prepared transactions) and of the oldest
  transaction, with alerts above 1,000,000 transactions and 300 s
  (configurable).
- Conformance: the database tests replay the fixed cases and seeded random
  sequences of the model and compare state, position, every step status and
  attempt count, journal, lease and pending compensation after every event.

## Consequences

- Concurrency limits per connection, model and provider (GW-19) are not part of
  WP4; they need the worker protocol (WP8).
- The fairness target of GW-67 (p95 ≤ 5 s) is not yet measured under load;
  WP10 runs that measurement.
- Database tests need a PostgreSQL 18.3 (`make test-db`, CI job `test-db`).
