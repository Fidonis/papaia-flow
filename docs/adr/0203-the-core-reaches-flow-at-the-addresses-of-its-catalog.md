---
adr: 0184
title: The core reaches Flow at the addresses of its catalog
status: Accepted
date: 2026-12-13
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - security
  - platform
supersedes: []
superseded_by: null
---

# ADR 0203: The core reaches Flow at the addresses of its catalog

> Amends ADR 0124 and ADR 0142 (address of the personal area), ADR 0127 and
> ADR 0173 (networks and transport of the relay), ADR 0128 (TLS of the
> relay) and ADR 0149 (paths of the way in). Issues #24 and #25.

## Context

On core 1.13 with Flow 0.1.0 the personal area (`me-web`) shows neither the
section "Workflows" nor the task list of Flow, and `papaia-ctl doctor`
reports `modules: fail` for Flow, although every container runs:

- `flow.me` named `https://flow-api:8444`, the main listener with Flow's own
  CA (ADR 0034). The area trusts the platform CA and, for one module,
  `personal-settings/module-ca/<module>.pem`. The core writes that file only
  for a declaration of contract version 1 with an `https` endpoint, from the
  suite PKI, and removes every other file in the folder, so the trust bundle
  `flow-pki-init` wrote there is gone after the next render. The call fails
  the certificate check.
- `flow.runs` named `flow-module-relay`, which joins the module network and
  `flow-relay` only. The core attaches its own services (`me-web` through
  `networks.attach`, the probe of `doctor`) to the app network; there the
  name does not resolve.
- The core hands the suite PKI (`PAPAIA_PKI_DIR`) to every add-on in every
  profile, but writes an address without `scheme` as `http` in `standard`
  and as `https` under `kritis` only, under a name the server certificate
  covers (module TLS). The relay listened with TLS whenever the PKI was
  there, so the `http` address of the catalog met a TLS listener.
- `doctor` asks `GET /healthz` of every catalog address and expects the kit
  form `healthz.v1`. The way in of flow-api ended `/healthz` with `404`, and
  the relay forwarded no probe.

## Decision

1. **`flow.me` names flow-api's way in**: `{service: flow-api, port: 8080,
   path: /api/v1/me/settings}`, without `scheme`, as `flow.use` does. In
   `standard` the catalog gives `http://flow-api:8080/...` and the way in
   speaks plain HTTP (ADR 0149); under `kritis` the core writes `https`, the
   way in presents flow-api's certificate of the suite PKI for the name
   `flow-api`, and the area checks it against the platform CA. The filter of
   the way in passes `/api/`, so every route of the area's contract is
   served there; the audience check per surface (ADR 0183) is unchanged. The
   main listener on 8444 keeps Flow's own CA and is no address of the
   catalog.
2. **The bundle writes nothing into `personal-settings/`.** The folder
   belongs to the core; `flow-pki-init` no longer mounts it and no longer
   writes a trust bundle of Flow's own CA there. The area trusts no CA of
   Flow.
3. **The relay joins the app network as well**, under the same alias
   `papaia-flow-api`. Other add-ons keep joining the module network only
   (`networks.join_addons[].network`, core generation 17); the core's own
   services reach the relay where the core attaches them. Under `kritis`
   the core names the relay `papaia-flow-api`, the name of its certificate,
   which resolves on both networks. This widens nothing: flow-api's way in,
   which passes every route under `/api/`, is on the app network already,
   and the relay forwards only the routes of `contract/relay-routes.yaml` to
   the clients named there.
4. **The relay speaks what the catalog names**: plain HTTP in `standard`,
   also with a certificate handed over, and TLS under `kritis`, where the
   profile refuses it without one. This is the rule of the way in (ADR
   0149, point 2).
5. **Every catalog address answers `/healthz` in the kit form.** The way in
   passes `/healthz` of flow-api (`{"status": "ok"}`, checks nothing, names
   nothing); `/readyz` with its checks and `/metrics` stay closed. The relay
   answers `GET /healthz` itself and forwards nothing for it.

## Consequences

- **Positive**: the personal area shows Flow's settings, data summary,
  export and task list; `doctor modules` reaches every entry of Flow in
  `standard` without a fault in Flow.
- **Positive**: Flow's own CA is trusted by nobody outside Flow.
- **Negative**: `/healthz` of flow-api is also served on the public host of
  the core's proxy. It carries the state only, as the kit requires for every
  module.
- **Neutral**: `/metrics` stays on its own port with a token (ADR 0081), so
  `doctor` cannot read `revocations_age_seconds` at a catalog address and
  reports that check as a warning.
- **Neutral**: under `kritis` the probe of `doctor` checks certificates
  against the trust store of its image, not against the platform CA, so it
  cannot verify any module under module TLS. That is a change of the core.
- **Negative**: an add-on that calls the relay with `https` in `standard`
  must follow the scheme of the catalog address, which says `http` there.
  papaia-assist takes `https` whenever `PAPAIA_PKI_DIR` is set; with the
  catalog's host `flow-module-relay` that call already failed the name check,
  since the relay's certificate names `papaia-flow-api` only, so it needs the
  same change on its side.

## Alternatives considered

- **The core writes `module-ca/papaia-flow.pem` from a CA the module
  declares for its entry of kind `me`.** Would keep Flow's own CA on a
  listener the area calls and needs a new key of the contract; core 1.13
  writes the file from the suite PKI only.
- **A declaration of contract version 1 with an `https` endpoint**, so that
  the core copies flow-api's CA. Version 2 takes address and audience from
  the catalog and has no endpoint; the way in already has a certificate of
  the suite PKI under `kritis`, which the area trusts.
- **The core attaches `me-web` and its probe to the module network.** Needs a
  change of the core and is not in core 1.13; the relay on the app network
  gives the same reach without widening it.

## References

- ADR 0034, ADR 0081, ADR 0124, ADR 0127, ADR 0128, ADR 0142, ADR 0149,
  ADR 0173, ADR 0183.
- Platform kit: `contract/exposes.md`, section Health (`healthz.v1`).
