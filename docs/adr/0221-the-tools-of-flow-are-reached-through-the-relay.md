---
adr: 0221
title: The tools of Flow are reached through the relay
status: Accepted
date: 2026-12-29
deciders:
  - marko-boehm
tags:
  - addon
  - suite
  - security
supersedes: null
superseded_by: null
---

# ADR 0221: The tools of Flow are reached through the relay

> Amends ADR 0070 (address of `flow.use`), ADR 0127 and ADR 0162 (routes of
> the relay) and ADR 0203 (addresses of the catalog). The audiences of ADR
> 0183 stay as they are.

## Context

The catalog entry `flow.use` (the MCP surface `use`) named flow-api's way in,
`flow-api:8080`. That name resolves on Flow's app network only. papaia-assist
calls the entry too (pairing `assist-gate` to `papaia-flow-use`), but joins
the module network `${PAPAIA_PROJECT}-papaia-flow-modules` and on purpose no
app network of Flow; the core also refuses a second join beside the offered
network. On an installation every tool of Flow failed there, although the
person had granted and the administrator had released it. The relay on the
module network answered `404` for `/mcp/use`.

## Decision

1. **`flow.use` names the relay**: `{service: flow-module-relay, port: 8080,
   path: /mcp/use}`, as `flow.runs` does. The relay is on the app network and
   on the module network (ADR 0203), so the chat, the personal area,
   papaia-work and papaia-assist all resolve it. Under `kritis` the core
   writes `papaia-flow-api`, the name of its certificate, which resolves on
   both.
2. **The relay forwards `POST /mcp/use` and no other MCP surface.** The
   surface answers plain JSON and keeps no session, so the relay stays a
   forwarder of whole answers. The body limit is the one of the surface, the
   time limit the 30 s of the other routes. Another method answers `405` from
   the relay: a client of the Streamable HTTP transport opens a stream with
   `GET` and reads `405` as "none here", but `404` as a fault.
3. **The route names an audience, no clients.** Who may call the tools is
   decided by the pairing an operator confirms: only then does a client get a
   token for `papaia-flow-use`. A fixed list in the relay would refuse a
   client paired later. The relay refuses a token without that audience with
   `403` and names the reason, also a token for `flow`, which flow-api would
   take on every route. The other rules hold as everywhere: a person's token,
   no service account. flow-api verifies the token and the person's rights.
4. **No origin label passes on that route.** flow-api trusts the label
   `X-Papaia-Origin-Label` from the clients of the REST routes.

## Consequences

- **Positive**: every paired client reaches the tools; no network, no contract
  generation and no change of the core is needed.
- **Positive**: another add-on needs no way to flow-api itself.
- **Negative**: the address is part of what an administrator confirmed.
  papaia-assist asks for the release of Flow's tools again, papaia-work for
  the approval of the server, once after the upgrade.
- **Negative**: the tools stop when the relay stops; before, the chat and
  papaia-work needed flow-api only.

## Alternatives considered

- **papaia-assist joins the app network of Flow.** Gives the assistant every
  service there; the core refuses it beside the offered network.
- **A second entry for other modules.** Two servers under one audience are
  refused by the core (PLT-54).
- **The alias `flow-api` for the relay on the module network.** Its own
  upstream has that name, and under `kritis` no certificate of the relay
  covers it.

## References

- ADR 0070, ADR 0127, ADR 0162, ADR 0183, ADR 0203
- `contract/relay-routes.yaml`,
  `packages/flow-services/tests/test_module_relay.py`,
  `deploy/tests/test_manifest_exposes_static.py`
