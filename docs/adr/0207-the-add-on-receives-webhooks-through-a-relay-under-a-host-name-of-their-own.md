---
adr: 0207
title: The add-on receives webhooks through a relay under a host name of their own
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - addon
  - providers
  - webhook
supersedes: null
superseded_by: null
---

# ADR 0207: The add-on receives webhooks through a relay under a host name of their own

> Closes the open point of ADR 0200 for the add-on: there the reverse proxy
> of the platform carries the name.

## Context

ADR 0200 put the webhook receiver into the standalone delivery, behind its
edge, under a host name of its own. The add-on had no receiver, so a
workflow of a platform installation could not start on a webhook of a shop,
a repository or a form service.

In the add-on the core's reverse proxy is the edge. An add-on declares its
web interfaces as `integration.nginx` entries (contract generation 12):
host key, service, port, websocket, body limit. The core names the host
(`<host_key>.<domain>`, renamed with `INGRESS_HOST_<KEY>`), creates the
proxy host, joins the proxy to the add-on's network `app`, and forwards the
whole host to the service; under `kritis` with TLS, checked against the
platform CA under the service's name. It knows no paths and no rate limits.

The receiver cannot sit on `app` itself: other members of the add-on and
the core's proxy share that network, and flow-doctor allows the provider
`webhook` one second network only, labelled `hooks`, whose other members
carry the role `hook-edge` (ADR 0200).

## Decision

1. `provider-webhook` runs in the add-on always, as in the standalone
   delivery: a shipped stream provider (`FLOW_SHIPPED_PROVIDERS`:
   `webhook`), on its own isolated network `flow-p-webhook`
   (`<base>.32.0/24`, shared with flow-ingress and flow-egress at
   `<base>.32.10`), with a certificate and signing secret from
   `flow-pki-init`. It reaches outside only the JWKS of `oidc` hooks,
   through flow-egress.
2. A new process `flow-hook-relay` (same image) is the edge: the only
   member of `app` that reaches the receiver, over the internal, isolated
   network `flow-webhook-in` (label `de.fidonis.flow.network: hooks`) they
   share with nothing else. It carries the role `hook-edge`, so flow-doctor
   needs no new exception.
3. The manifest declares a second ingress entry: host key `hooks`, service
   `flow-hook-relay`, port 8080, body limit `1m`. No profile: the core
   creates the host whenever Flow is installed.
4. The relay does what the edge of ADR 0200 does and the core's proxy
   cannot: it forwards only `POST /hooks/{path}` with a path the receiver
   can serve, query unchanged, and answers `404` to everything else (also
   `/healthz`); a body above 1 MiB (GW-04) gets `413` unread; a sender above
   20 requests per second (burst 40) gets `429` with `Retry-After`. The
   sender is the last entry of `X-Forwarded-For`, which the core's proxy
   appends, else the peer; limiter and address are those of flow-api's way
   in. Its read timeout (35 s) lies above the longest answer wait of
   ADR 0121 (30 s). Request headers pass except those of the hop, since
   signature headers differ per sender; the receiver decides what a run
   sees. The relay holds no secret and checks no signature.
5. TLS follows what the core's proxy speaks, as on flow-api's way in
   (betrieb K-03): plain HTTP under `standard`, also when the suite PKI is
   handed over; under `kritis` the relay presents its server certificate of
   the suite PKI for the name `flow-hook-relay` (manifest `pki.services`),
   and the profile refuses the start without one. Between relay and receiver plain HTTP on the internal
   network (ADR 0110).
6. `mtls` hooks are not served, as in the standalone delivery: the core's
   proxy ends TLS.

## Consequences

- A workflow of a platform installation can start on a webhook of a system
  outside, under `https://hooks.<domain>/hooks/<path>`; the core's proxy
  list names the host, the operator the DNS record.
- Two more processes (256 MB and 128 MB), two more networks, one more host
  of the core's proxy and, under `kritis`, one more certificate.
- The host exists while no hook is declared; every path then answers `404`.
- The rate limit is per relay process, not shared with the core's proxy.

## Alternatives considered

- **A path under the console host, through flow-api** - rejected for the
  reasons of ADR 0200 (reachability, limits, separate name), and flow-api
  would get a way to the receiver.
- **The receiver on `app`** - rejected: next to the core's proxy and every
  other member of `app`, and against the network rule of flow-doctor.
- **A byte relay (socat) like flow-link-in** - rejected: no path filter, no
  body limit and no rate limit, and under `kritis` the receiver would need
  a suite certificate under the relay's name.
- **Reusing flow-module-relay** - rejected: it forwards person calls with
  tokens to flow-api; webhooks carry no person and go elsewhere.

## References

- ADR 0090, ADR 0110, ADR 0121, ADR 0128, ADR 0200
- `deploy/papaia-addon/docker-compose.yml` (`provider-webhook`,
  `flow-hook-relay`), `deploy/papaia-addon/papaia-app.yaml`
  (`integration.nginx`, `pki.services`),
  `packages/flow-services/src/papaia_flow_services/hook_relay.py`
