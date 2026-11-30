---
adr: 0173
title: The module relay runs whenever Flow runs
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - suite
  - security
supersedes:
  - 0127
superseded_by: null
---

# ADR 0173: The module relay runs whenever Flow runs

> Amends ADR 0127, point 1 and its neutral consequence: the relay no longer
> sits behind the profile `flow-modules`, and "without the profile nothing
> changes" no longer holds. Routes, callers, transport and the checks of
> flow-api stay as decided in ADR 0127, ADR 0129, ADR 0130 and ADR 0162.

## Context

The catalog entry `flow.runs` (ADR 0130) always names the relay
`flow-module-relay:8080`. The relay and its named, internal network
`${PAPAIA_PROJECT:-papaia}-papaia-flow-modules` existed only with the
profile `flow-modules`. In a default install the address in the catalog did
not resolve, and a module that joins the network through the core key
`networks.join_addons[].network` (add-on contract generation 17 of the core)
found no network to join. Installing a consuming module needed a manual
profile change on Flow's side, against FLO-44 (installation without manual
steps) and in the way of FLO-39 (starting runs from a conversation).

## Decision

1. **No profile.** `flow-module-relay` runs whenever Flow runs. With it, the
   named, internal network `${PAPAIA_PROJECT:-papaia}-papaia-flow-modules`
   exists whenever Flow runs. Nothing else of Flow joins that network; the
   relay stays Flow's only member of it.
2. **The offer and the relay exist together.** An entry in the catalog that
   names an address no container serves is a broken promise; the core
   derives the network of the offer from the entry's `address.service`, so
   the relay must be on it whenever the entry is published.
3. **Why always-on is acceptable.** The relay holds no key and no token. It
   forwards only the routes of `contract/relay-routes.yaml` to the callers
   of `security/azp-allowlist.json`; every other path answers `404` without
   reaching flow-api, and flow-api checks token and rights of the person on
   every call. Nobody reaches the network unless the core joins a module to
   it, and the core joins only the services a module lists.
4. **How a module joins.** A consuming module names Flow and the network
   under `networks.join_addons` with `network:`; it no longer declares the
   network as a hand-made external network. The exposes entry stays as it
   is: exposes v1 has no network field.

## Consequences

- **Positive**: a default install of Flow offers `flow.runs` at an address
  that resolves on the modules network; installing the assistant or Studio
  needs no change on Flow's side.
- **Negative**: one more container (128 MiB limit) and one more network in
  every install, also where no module calls Flow.
- **Neutral**: routes, callers, transport rules under `kritis` and the TLS
  of the suite PKI (ADR 0128) are unchanged. An install that had set the
  profile `flow-modules` keeps working; the profile name is no longer used.

## Alternatives considered

- **Keep the profile and switch it on in the installer** — the catalog entry
  would still name an address that may not exist, and every consumer would
  depend on a setting on Flow's side.
- **Publish `flow.runs` only with the profile** — exposes v1 has no
  condition on an entry; the manifest would have to change per install.
- **Join consumers to Flow's app network** — exposes every route of
  flow-api (rejected in ADR 0127).

## References

- ADR 0127, ADR 0128, ADR 0129, ADR 0130, ADR 0162; FLO-39, FLO-44.
- Tests: `deploy/tests/test_module_relay_default_static.py` (render without
  `COMPOSE_PROFILES`), `deploy/tests/test_module_relay_network_live.py`
  (probe on the modules network, with `PAPAIA_FLOW_TEST_IMAGE`),
  `deploy/tests/test_addon_static.py::test_other_modules_reach_flow_api_only_through_the_relay`.
