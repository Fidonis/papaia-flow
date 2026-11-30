---
adr: 0127
title: Other modules start runs as the person through a relay
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - api
  - identity
  - deployment
  - suite
supersedes: null
superseded_by: 0129
---

# ADR 0127: Other modules start runs as the person through a relay

> Superseded in part by ADR 0129 on 2026-11-21: point 3 (`exchange_clients`)
> no longer holds. Flow's setup changes no client of another module; other
> modules reach Flow through the platform's pairings, which assign the
> scope `aud-flow`. The relay, the checks of flow-api and the offer stay.
>
> Amended by ADR 0173 on 2026-11-24: the relay and the network
> `${PAPAIA_PROJECT}-papaia-flow-modules` no longer sit behind the profile
> `flow-modules`; they exist whenever Flow runs. "Without the profile
> `flow-modules` nothing changes" no longer holds, and a consuming module
> joins the network through the core (`networks.join_addons[].network`)
> instead of as a hand-made external network.

## Context

papaia Studio apps collect requests that continue as Flow workflows. Studio's
gateway exchanges the signed-in person's token for the audience `flow`
(RFC 8693) and calls `POST /api/v1/runs` with `{workflow, input}` or
`POST /api/v1/workflows/{name}/signals` with `{signal, correlation, payload}`
(Studio ADR-0071, contract `studio-flow`, proposal FLOW-P01). Of the answer
it keeps `run_id`/`state` or `woken`. The routes and answers exist in
flow-api. Three things were missing: flow-api is only on Flow's own
networks and the core's app network, the gateway's client has no way to an
exchanged token for `flow` with `person_id`, and Studio cannot discover Flow.

## Decision

1. **Relay.** `flow-module-relay` (profile `flow-modules`) is the only member
   of the named, internal network `${PAPAIA_PROJECT}-papaia-flow-modules`
   that reaches flow-api (network `flow-relay`). It listens as
   `papaia-flow-api:8080` and forwards exactly `POST /api/v1/runs`,
   `POST /api/v1/workflows/{name}/signals` and `GET /api/v1/runs/{run_id}`
   (the read of one run for "my runs"); every other path, the MCP surfaces,
   probes, metrics and the command listener of flow-control answer `404`
   without reaching flow-api. Only the needed request headers pass, the body
   is limited to 1 MiB, and of the answer status, body, `content-type`,
   `retry-after` and `www-authenticate` pass. The relay holds no key and no
   token and verifies flow-api with the API's CA bundle.
2. **No new trust.** flow-api verifies issuer, audience `flow` and
   `person_id` as for every caller and applies the person's permissions
   (`start_workflow` on the folder, also for a signal). The run's
   `started_by` is the person. A token for another audience is refused.
3. **Realm** (superseded by ADR 0129). `exchange_clients` in `idp-setup.toml` names the clients of
   other modules (papaia Studio: `papaia-studio-gateway`). The action
   `idp-setup` gives each the client scope `flow` with the audience `flow`
   and the scope `person-id` as default scopes; other clients get neither.
4. **Discovery** (superseded by ADR 0130). The manifest offers `flow.runs` (`kind: flow_provider`,
   `url: http://papaia-flow-api:8080`, `audience: flow`,
   `token_exchange: true`) under `exposes:` for the platform services
   catalogue (CORE-P01); cores without the key ignore it.
5. **Transport.** Plain HTTP inside the internal module network under
   `standard`, as the Studio contract allows for this channel. Under
   `kritis` the relay refuses to start without `FLOW_RELAY_CERT` and
   `FLOW_RELAY_KEY`, and `FLOW_RELAY_UPSTREAM` must be `https`.

## Consequences

- **Positive**: Studio starts runs as the person with Flow's own rules and
  audit; nothing else of flow-api is reachable from the module network.
- **Negative**: a further container and network; the consuming module must
  join the network as external.
- **Neutral**: without the profile `flow-modules` nothing changes.

## Alternatives considered

- **Attach Studio to Flow's app network** — exposes every route of flow-api.
- **A header naming the person** — Flow would trust another module's claim.

## References

- Studio ADR-0071, contract `studio-flow`, FLOW-P01; ADR 0039, ADR 0044,
  ADR 0057, ADR 0069, ADR 0110.
- Tests: `packages/flow-services/tests/test_module_relay.py`,
  `packages/flow-services/tests/test_idp_setup.py::test_settings_that_would_change_foreign_clients_are_refused`
  (since ADR 0129),
  `packages/flow-services/tests/test_oidc.py` (wrong audience),
  `deploy/tests/test_addon_static.py` (relay wiring).
