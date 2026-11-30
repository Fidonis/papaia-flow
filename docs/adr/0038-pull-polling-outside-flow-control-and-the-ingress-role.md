---
adr: 0038
title: Pull polling outside flow-control, the ingress login role and the uvicorn pin
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - services
  - security
supersedes: null
superseded_by: null
---

## Context

In WP8 `flow-control` polled `pull` providers itself and therefore joined the
provider networks, although it holds the database connection. In the dev stack
`flow-ingress` connected as the database owner instead of the restricted
ingress role (OP-07). `MTLSProtocol` subclasses uvicorn's `H11Protocol`, so an
uvicorn update can break client certificate handling silently. The client
chose the safer option for each point.

## Decision

1. **`flow-poller`** runs pull jobs. It has no database access and
   authenticates to `flow-control` with a worker certificate of pool
   `poller`. Two endpoints of the worker protocol serve it:
   `polls/claim` (due jobs, each claim raises the epoch) and `polls/deliver`
   (one page, fenced by the epoch, stored by `PgIngress` in `flow-control`).
   The pool `poller` receives no steps; other pools receive no pull jobs.
   `flow-control` is in no provider network; `flow-doctor` accepts the roles
   `worker`, `ingress` and `poller` there and reports `control` as a foreign
   member.
2. **Ingress login role.** `flow-control` provisions the role `flow_ingress`
   at start when `FLOW_INGRESS_DB_PASSWORD` names a password file:
   `CREATE`/`ALTER ROLE … LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`
   with the grants of `roles.ingress_grants` only. The password literal is
   quoted by the server (`format('%L')`). The dev stack's `flow-ingress`
   connects with this role.
3. **uvicorn** is pinned exactly (`==0.54.0`) in every package that serves
   HTTP; a test fails when `H11Protocol` no longer offers what
   `MTLSProtocol` relies on.

## Consequences

- One more service in the `flow` profile and a certificate per poller.
- A pull job now crosses the worker protocol twice per page; the epoch fence
  is unchanged.
- An uvicorn update needs a deliberate change of the pin and the guard test.
