---
adr: 0022
title: Backups: UNLOGGED table for session tokens and a freeze target
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - operations
  - security
supersedes: null
superseded_by: null
---

# 0022. Backups: UNLOGGED table for session tokens and a freeze target

## Context

Subject tokens must never survive a restore (OP-18, SE-39 b). A paused host must not cause duplicate effects (OP-92, OP-93).

## Decision

- Session tokens live in an `UNLOGGED` table; after every restore path it is empty (verified per path by spike (h)).
- The maximum pause without `needs_review` and `needs_reauth`, measured by spike (h), becomes the freeze target value.

## Consequences

- **Positive**: tokens are excluded from backups by construction.
- **Negative**: a database crash or failover sends all person sections to `needs_reauth`.

## References

- Specification: OP-18, OP-92, OP-93; B-06, B-08; ENTSCHEIDUNGEN B4; M0 (h)

## Spike result (M0)

Measured in spike (h), record [MP-h](../m0/MP-h.md). Status stays Proposed
until the client decides.

- The UNLOGGED token table is empty after a restore from a hot volume copy
  (papaia-ctl backup equivalent), `pg_basebackup`, point-in-time recovery and
  after a database crash. It is **not** empty after a cold copy taken after a
  clean shutdown, nor after a clean restart of the same server: PostgreSQL
  resets unlogged relations only after an unclean stop. The abort criterion of
  5.3 (h) is therefore formally met for the cold copy.
- Proposed fallback (measured, 0 usable tokens on every path): each token row
  records `pg_postmaster_start_time()` of the writing server and is usable only
  while it equals the current start time; the recovery hold (OP-21) also
  truncates the table. Consequence: a clean database restart sends live
  `caller` sections to `needs_reauth`, as a crash already does.
- Freeze: leases are extended by the gap detected on the monotonic clock;
  `flow_freeze_seconds` deviated ≤ 0.84 s from the real pause (threshold 5 s).
  No duplicate effect and no lost event at 30 s, 1, 2, 4, 6 and 10 minutes.
  `needs_review` only for `at_most_once` actions in flight whose own deadline
  passed during the pause, never more than their number.
- Proposed freeze target value: ≤ 30 s (highest measured pause without
  `needs_review` and `needs_reauth` with actions in flight); the duration of a
  real Flow volume backup is still to be measured.

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
