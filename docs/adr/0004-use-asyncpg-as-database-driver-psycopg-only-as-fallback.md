---
adr: 0004
title: Use asyncpg as database driver, psycopg only as fallback
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - database
  - dependencies
supersedes: null
superseded_by: null
---

# 0004. Use asyncpg as database driver, psycopg only as fallback

## Context

Flow needs `LISTEN/NOTIFY` and advisory locks on PostgreSQL 18 (AR-50). asyncpg is Apache-2.0; psycopg 3 is LGPL-3.0-only and would need an ADR exception. asyncpg drops listeners and advisory locks when a connection returns to the pool.

## Decision

- asyncpg is the driver of Flow. Wake-up listener and leader lock each use a dedicated connection outside the pool.
- psycopg 3 is the fallback only if spike (a) shows that asyncpg does not carry `LISTEN/NOTIFY` or advisory locks; that would need its own ADR on the LGPL.

## Consequences

- **Positive**: permissive license, no exception needed.
- **Negative**: dedicated connections must be managed explicitly.

## Spike result (M0)

Measured in spike (a), see `docs/m0/MP-a.md`. The leader advisory lock on a
dedicated asyncpg connection carried every takeover (0.88 s after SIGKILL,
11.46 s after a network cut through server-side TCP keepalives). `LISTEN` on a
dedicated connection gave trigger to start p95 0.005 s against 0.97 s with the
fallback poll only. No case for the psycopg 3 fallback appeared.

Recommended status: Accepted (the status stays Proposed until the decision).

## References

- Specification: AR-50; 4.7 (W6); M0 (a)

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
