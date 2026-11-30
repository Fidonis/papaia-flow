---
adr: 0044
title: Separate flow-api process with commands to the leader
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - api
  - security
supersedes: null
superseded_by: null
---

## Context

In M1 the leader of `flow-control` served the REST API and the MCP surfaces
on a second listener (ADR 0039, decision 1), because writes on runs carry the
leader epoch (AR-28) and the interpreter lives there. Part 3 wants the
opposite: `flow-control` has no listener reachable from outside, its callers
are `flow-api`, `flow-ingress`, `flow-edge` and workers, each over mTLS with
its own identity, and `flow-api` has no read right on the tables of tokens,
secrets and provider key material (SE-39 a, e). M2 WP3 moves the API out.

## Decision

1. **Own process.** `flow-api` (console script, container `flow-api`)
   serves the REST API and both MCP surfaces. It holds no leader lock; any
   number of instances may run.
2. **Reads with its own role.** `flow-api` logs in with the role of
   `api_grants`: its own tables (`flow_api.idempotency`, drafts in
   `flow_api.deployments`), the access model (`flow_access`), and read-only
   `flow_exec.runs`, `queue`, `step_states`, `journal`, `audit`,
   `flow_providers.subscriptions`, `events` and the columns of
   `flow_providers.providers` without `signing_keys`. No privilege on
   instances, callbacks, artifacts, attempt marks, leadership or commands.
   A row policy on `flow_api.deployments` lets the role insert drafts only.
   `flow-control` provisions the role like the ingress role
   (`FLOW_API_DB_PASSWORD`).
3. **Every change is a command.** Start, cancel, review decision, retry and
   replay of runs, activation of a deployment, registration of a provider
   and the reset of a subscription position are commands to the leader:
   `POST /control/v1/commands/{name}` on the command listener
   (`FLOW_COMMAND_PORT`). The listener trusts only the service intermediate
   of the Flow CA and accepts only the client certificate `service/api`
   (`api.service.flow.internal`, `flow-pki issue client api`); a server
   certificate of the same CA has no client usage and fails the handshake.
   `flow-api` authorises every request itself before it sends a command
   (WP1, WP2). `flow-control` plans an activation again and computes digest
   and lock file itself instead of taking them from the caller.
4. **No second effect.** A command carries the id `sha256(subject, key,
   request fingerprint)`. `flow-control` stores the answer under this id for
   24 h (`flow_api.commands`), so a command repeated because the answer was
   lost on the way back returns the stored answer. A failed command stores
   nothing and the idempotency key of the API is released, as before.
5. **Leader away.** Reads go on. A command fails with
   `FLOW-API-CONTROL-UNAVAILABLE` (503); the request can be repeated with the
   same idempotency key.
6. **Dev stack.** `flow-api` publishes `127.0.0.1:58443`, is in `default`
   (Keycloak, published port), `flow-data` and the internal network
   `flow-commands`; `flow-control` is in `flow-data`, `flow-workers` and
   `flow-commands`, no longer in `default`, and publishes nothing.

This amends decision 1 of ADR 0039.

## Consequences

- SE-39 e "no listener reachable from outside" holds for the dev stack;
  the database role of `flow-control` is still the owner role, a separate
  role for `flow-control` comes with the installation (B-04).
- Passing the person's session token through to `flow-control` (SE-39 a)
  is needed only for `caller` sections, which run under the fallback of
  SE-39 d; it comes with them.
- Commands that are lost between the start of execution and the storing of
  the answer by a leader change are not deduplicated; the run start itself
  is fenced (AR-28).
- Installations that ran M1 drop the API listener of `flow-control`; the
  dev volume keeps its certificates, `pki-init` adds the client certificate.
