---
adr: 0232
title: Another module client of the relay starts runs
status: Proposed
date: 2026-12-30
deciders:
  - WilhelmSebastian
tags:
  - api
  - suite
  - security
supersedes: null
superseded_by: null
---

# ADR 0232: Another module client of the relay starts runs

> Adds a caller to one route of ADR 0162. The rule of the relay, its answers
> and the checks of flow-api stay as decided in ADR 0127, ADR 0129 and
> ADR 0162; ADR 0202 (what a person may start), ADR 0137 (the delegation
> `flow.run`) and ADR 0221 (the tools) hold as they are.

## Context

Another module of the platform starts runs as a person who is not signed in at
that moment. The person granted its client the start, and the client exchanges
a token from that offline session for the audience `flow`. The relay is its
only way to flow-api and names Studio's gateway and the assistant's gate for
`POST /api/v1/runs`; every other client gets `403 FLOW-RELAY-CLIENT-REFUSED`.

## Decision

1. **One route.** The client may call `POST /api/v1/runs`. Its id stands in
   `contract/relay-routes.yaml` and `security/azp-allowlist.json`.
2. **Nothing else at the relay.** The listing of startable workflows, the input
   schema, the state of a run, tasks and signals answer it `403
   FLOW-RELAY-CLIENT-REFUSED`: it calls none of them. A route it needs later is
   added to the contract then. `POST /mcp/use` names no clients (ADR 0221): it
   asks for the audience `papaia-flow-use`, so it is out of reach only while
   the client is paired with `flow` alone. A pairing with `papaia-flow-use`
   would open the tools to it; this decision needs none.
3. **No rule of its own.** The relay demands a person's token with a session
   (`sid`) from it as from every module, so the token of a service account
   starts nothing. flow-api applies the person's rights, the trigger rule and
   the input schema, and flow-control demands her delegation `flow.run`. The
   run keeps the client as the module that started it.
4. **The pairing opens the way.** The list names who may call a route; the
   token comes from the pairing of the client with `flow` (w), which an
   operator confirms. Without it the identity provider refuses the
   exchange.
5. **The origin label is allowed, not needed.** flow-api takes
   `X-Papaia-Origin-Label` from every client of the contract. The label is
   stored in the input of the run, so it names the module or its app, never a
   person or an address.
6. **The module network only.** The limit to one route holds at the relay, not
   at flow-api: flow-api takes a person's token for `flow` from every client on
   every route of its API, with the person's rights; only decisions ask for a
   named client (ADR 0147). So the service that holds these tokens joins the
   module network `${PAPAIA_PROJECT}-papaia-flow-modules`
   (`networks.join_addons[].network`, ADR 0173) and never Flow's app network,
   on which flow-api itself answers.

## Consequences

- **Positive**: a run started for an absent person has her rights and her
  delegation, by the rule every module follows.
- **Negative**: whoever holds the key and the offline tokens of that client
  can start what those persons may start, also while they are absent. The
  bounds are the person's rights, her two delegations, the emergency stop and
  the pairing; each of them ends it.
- **Negative**: Flow cannot enforce point 6. The module declares its networks,
  and the review of its manifest checks them.
- **Neutral**: a stack without that module has no such client; the entry in the
  list lets nobody in.

## Session of the exchanged token

The relay refuses a token without `sid`. Measured on 2026-12-30 with Keycloak
26.7.0, a realm with standard token exchange and a confidential client: after
a sign-in with the code flow and `offline_access`, the refreshed token and the
token exchanged from it for `flow` both carry the `sid` of the offline
session, also when no browser session of the person is left, and no
`client_id`. The realm of the platform was not part of that measurement; its
policy for audiences of persons demands the same `sid` of the subject token.

## Addendum (2027-01-01): the client signals its runs

A run the client started may ask the person something and wait for the answer.
The client has to wake it, so it is named for a second route,
`POST /api/v1/workflows/{name}/signals`, and no other. Point 2 holds for the
rest, and the pairing is the same (w). What it may send there is limited by
ADR 0238: one signal name, always for a named run of the person, without
payload. The signal therefore brings no content into a run, and it reaches no
run of another person.

## Alternatives considered

- **Every client with a confirmed pairing, as for the tools (ADR 0221)** — the
  audience `flow` opens every route of the relay, decisions included.
- **The listing and the input schema as well** — the client calls neither; the
  routes would only widen what it can read.

## References

- ADR 0127, ADR 0129, ADR 0137, ADR 0147, ADR 0162, ADR 0202, ADR 0221; #251
- `contract/relay-routes.yaml`, `security/azp-allowlist.json`
- Tests: `packages/flow-services/tests/test_module_relay.py`,
  `packages/flow-services/tests/test_studio_listing_db.py`,
  `packages/flow-services/tests/test_decision_clients.py`,
  `deploy/tests/test_addon_install_static.py`
