---
adr: 0039
title: REST API, MCP surfaces and CLI of M1
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - api
  - cli
  - security
supersedes: null
superseded_by: null
---

## Context

WP9 delivers the REST API with OpenAPI and idempotency keys (FA-19), the CLI
for every API action of M1 (FA-12), identical codes in API and CLI (FA-14),
the capability diff (FA-17), the two MCP surfaces (FA-20), `flow workflow
migrate` (FA-21) and the error catalogue in German and English (FA-30). Full
RBAC with folders and four-eyes rules is M2; M1 needs who calls and which
role they hold. Writes on runs are fenced by the leader epoch (AR-28), and
the interpreter that plans runs lives in `flow-control`.

## Decision

1. **Placement.** The API and both MCP surfaces are served by the leader
   `flow-control` on a second TLS listener (`FLOW_API_PORT`), so writes
   carry the leader epoch and activated deployments are loaded into the same
   interpreter. A separate `flow-api` process follows with RBAC in M2.
2. **One operation table.** `api.OPERATIONS` defines routes, roles,
   idempotency and the OpenAPI description (`/api/v1/openapi.json`); the
   description contains every route by construction and a test compares
   both. Resources: `workflows`, `runs`, `providers`, `subscriptions`,
   `events`.
3. **Idempotency.** Every writing operation requires `Idempotency-Key`. Table
   `flow_api.idempotency` keys by caller and key; the first request inserts
   the key as pending, stores its answer on success and deletes the key on
   failure. A repetition with the same method, path and body gets the stored
   answer with `Idempotency-Replayed: true`; another request with the same key
   is rejected (422), a repetition while the first runs gets 409. Keys expire
   after 24 h. MCP tools that write require an `idempotency_key` argument.
4. **Authentication.** Bearer access tokens of the identity provider:
   `RS256` only, key by `kid` from the JWKS (refresh at most once a minute on
   an unknown `kid`), issuer, audience `flow`, `exp`/`nbf` with 30 s leeway,
   `typ` `Bearer`. Roles are the `flow-*` realm roles; each operation names
   the roles it accepts. Activating a deployment needs `flow-deployer` or
   `flow-admin`; `flow-author` may store drafts.
5. **Deployments.** `POST /workflows` validates, builds the lock file and
   stores the deployment (`flow_api.deployments`) as `active` (superseding the
   previous one) or `draft`. Runs start only from `active` deployments. In M1
   the digest a run carries is the definition digest the interpreter keys by;
   the lock file's deployment digest is stored with the deployment.
6. **MCP.** JSON-RPC 2.0 over HTTP `POST` (request/response part of the
   Streamable HTTP transport) at `/mcp/use` and `/mcp/build`, implemented
   without a third-party SDK. `use`: `find_workflows`, `run_workflow`,
   `get_run`, `list_tasks` (references only), trimmed per caller. `build`:
   validate, plan, diff, read, `create_draft`; no tool approves, activates or
   decides, and a draft created there stays `draft`.
7. **CLI.** `flow` (console script of `papaia-flow-services`). `workflow
   validate|diff|plan|test|migrate` work offline with the capabilities of the
   shipped providers (`--remote` uses the API). `workflow apply` derives its
   idempotency key from file and state. `workflow test` is a dry run: it
   validates, plans and shows the first steps for a sample event. `provider
   test` runs the conformance suite. There is no import of foreign formats
   (ADR 0024).
8. **Error catalogue.** `papaia_flow_services/catalogue/{de,en}.json` holds
   text, cause and next step for every `FLOW-*` code in the sources, every
   action error class and every delivery rejection reason of the contract;
   `make lint` runs `scripts/check_error_catalogue.py`.
9. **Run input of trigger events.** The consumer passed `{"trigger": event}`
   as run input, while the interpreter reads the run input as `trigger`, so
   `${trigger.data…}` found nothing. The run input is now the event itself,
   for consumer, replay and API start alike.

## Consequences

- The API is only available on the leader; a takeover restarts it.
- Exposing the listener in the dev stack (port, certificate name, network
  to the identity provider) is open; the services stay without published
  ports until then.
- The RBAC model of M2 replaces the coarse role sets of `api.py`.
