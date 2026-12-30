---
adr: 0199
title: The add-on ships http, soap and sql through the exit of the platform
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - egress
  - providers
supersedes: null
superseded_by: null
---

# ADR 0199: The add-on ships http, soap and sql through the exit of the platform

> Amends decision 5 of ADR 0120 ("no leg of flow-egress") for the add-on.
> The notification channel inside the installation is unchanged.

> Point 6 amended by ADR 0229 on 2026-12-30: a provider an add-on brings may
> have one second, labelled network to services of its own add-on.

## Context

The standalone delivery ships the providers `http`, `soap` and `sql`, each
on a network of its own, out only through the `CONNECT` listener of
flow-egress. The add-on shipped `http` only in the profile `flow-notice`,
without a leg of flow-egress, so that it reached nothing outside the
installation (ADR 0120). `soap` and `sql` were not shipped at all. A
workflow of the add-on could therefore call no web service, no SOAP service
and no database, although the release rules, the approval of connections
and the egress checks were the same as in the standalone delivery.

ADR 0120 rejected flow-egress **on the shared network of the platform**: it
would give every provider a road inside. That concern stays. A leg of
flow-egress on the provider's own network is something else: it is the way
`files`, `mail` and the link bridge already take, and flow-egress asks the
exit of the platform (`papaia-egress`, ADR 0131) for every tunnel.

## Decision

1. `provider-http` is always on, no longer in the profile `flow-notice`. It
   gets a leg of flow-egress (`<base>.24.10`), `HTTPS_PROXY` to it and
   `NO_PROXY: flow-ingress`, a scrape token and a Prometheus job.
2. The notification channel keeps its own way. Only `http/event@1` uses an
   internal target, with a client that ignores the proxy settings
   (`trust_env=False`), through the relay `flow-notice-out` of the profile
   `flow-notice`. The network `flow-notice-out` stays shared by
   `provider-http` and the relay only. The rule against internal names for
   every other call is unchanged.
3. `provider-soap` (`<base>.25.0/24`) and `provider-sql` (`<base>.27.0/24`)
   are shipped as `provider-mail`: one isolated internal network each,
   shared with flow-worker, flow-ingress, flow-egress (`.10`) and
   flow-prometheus; own certificate, own signing secret towards flow-ingress
   (SE-91), scrape token and job.
4. `http`, `soap` and `sql` are registered as shipped providers
   (`FLOW_SHIPPED_PROVIDERS`) and listed in `egress.json`, so flow-control
   counts them as behind flow-egress and hands out the secrets of their
   connections (ADR 0053).
5. Targets in the LAN (a database, an ERP) leave through the exit of the
   platform as every other target; the operator allows them there. Flow
   does not open a second way out.
6. flow-doctor allows one exception to "exactly one network per provider"
   (B-04): the provider `http` of the own project may have one second
   network labelled `de.fidonis.flow.network: notice`. That network must be
   internal with an isolated gateway like any provider network, and every
   other member must carry the role `notice-relay`; an empty one (profile
   off) passes. Any other second network, the same label on another
   provider, or a provider an add-on brings stays an error. Both stacks
   give `flow-notice-out` the isolated gateway and the label, the relay the
   role. Without this, ADR 0120 already failed the doctor whenever the
   profile was on (two networks, gateway with NAT); with `provider-http`
   always on it would fail every installation.

## Consequences

- A workflow of the add-on can call web services, SOAP services and
  PostgreSQL databases under the same approval and egress rules as the
  standalone delivery.
- Existing installations that registered `http` by hand (step 1 of
  "Assistant module as a channel") are registered again at every start of
  flow-control with the shipped endpoint `https://provider-http:8443`, which
  is the endpoint the manual step named.
- The image pinned in the compose file (`0.1.0`) lacks the IPv4 pinning of
  flow-egress and the tunnel of the `sql` provider; both arrive with the next
  image. With `0.1.0`, `sql` reaches only servers named with `via`.
- Three more processes (about 768 MB of memory limits).
- flow-doctor knows one named exception to its network rule; it is the
  price of keeping the relay off the provider's network, where it would
  sit next to the listeners of flow-ingress and flow-egress.

## Alternatives considered

- **Keep `http` inside only and ship a second provider for outside** -
  rejected: two certificates, two registrations and two names for one
  contract, and a workflow author would have to pick the right one.
- **flow-egress on the shared network** - still rejected, for the reason of
  ADR 0120.
- **`sql` with an own forward per database (`via`) only** - rejected as the
  default: every database would need a change of the deployment; `via`
  stays for servers that the exit of the platform cannot reach.

## Open

- No add-on installation was run with these providers yet; the static
  checks and the bundle smoke cover the wiring.
- `soap` and `sql` have no hint of their own in the installer of the
  platform for allowing LAN targets at the exit.

## References

- ADR 0053, ADR 0090, ADR 0098, ADR 0120, ADR 0131
- `deploy/papaia-addon/docker-compose.yml`, `deploy/papaia-addon/README.md`
