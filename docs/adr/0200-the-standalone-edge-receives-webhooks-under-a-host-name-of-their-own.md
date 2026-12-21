---
adr: 0200
title: The standalone edge receives webhooks under a host name of their own
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - edge
  - providers
  - webhook
supersedes: null
superseded_by: null
---

# ADR 0200: The standalone edge receives webhooks under a host name of their own

> Ships the receiver of ADR 0090 in the standalone delivery, as OP-34 and
> ADR 0110 ask: behind the TLS proxy, with a host name of its own.

## Context

The provider `webhook` receives signed webhooks of senders outside (a
shop, a repository, papaia Studio) and delivers them to flow-ingress. It
was built and tested (ADR 0090, ADR 0121), but only the development stack
started it, on `127.0.0.1`. The standalone delivery had no way for a sender
to reach it, so a workflow could not start on "an order came in" or "a
form was sent".

OP-34 and ADR 0110 already decided where the receiver sits: behind the TLS
proxy, under a host name of its own. A path under the host of the console
was considered and rejected for this record:

- the console host would have to be reachable for every sender, while an
  operator may keep it inside;
- the limits of the console (sign-in rate, small bodies, short reads) and
  those of webhooks differ;
- a separate name can get its own certificate, DNS record, firewall rule
  and logs, and can be switched off alone.

## Decision

1. `provider-webhook` runs in the standalone delivery always. It is
   registered as a shipped stream provider (`FLOW_SHIPPED_PROVIDERS`:
   `webhook`), delivers to flow-ingress over the stream bridge on its own
   isolated network `flow-p-webhook` (`10.231.32.0/24`, shared with
   flow-ingress and flow-egress), and reaches outside only the JWKS of
   `oidc` hooks through flow-egress (`10.231.32.10`).
2. Senders reach it only through the edge. The edge and the receiver share
   the internal, isolated network `flow-webhook-in` and nothing else; the
   edge talks plain HTTP to the receiver's port there (ADR 0110), TLS ends
   at the edge.
3. `flowctl hooks --host NAME` sets `FLOW_HOOK_HOST`. `flow-pki-init` then
   issues the edge certificate with both names, and flowctl writes
   `config/edge/hooks.conf`: a server for that name that forwards only
   `/hooks/` and answers 404 to everything else, with a rate limit per
   sender address (20 requests per second, burst 40), the body limit of
   GW-04 (1 MiB) and a read timeout of 60 s, above the longest answer wait
   of ADR 0121. The server of the console answers 404 under `/hooks/`.
   `flowctl hooks --off` removes the server and the second name.
4. flow-doctor's rule "exactly one network per provider" gets its second
   named exception (after ADR 0199): the provider `webhook` may have one
   second network labelled `de.fidonis.flow.network: hooks`, internal and
   isolated, whose other members carry the role `hook-edge`. The edge
   carries that role.
5. `mtls` hooks are not served by the standalone delivery: the edge ends
   TLS, so the receiver never sees a client certificate, and such a hook
   answers `401` on the plain listener. `standard`, `hmac` and `oidc` hooks
   work; a shared secret comes from the approved connection the trigger
   names, by lease (ADR 0089). Such a connection names no host (ADR 0201);
   only an `oidc` hook with `jwks_url` needs the host of its key set.
6. flowctl creates no DNS record. It names the record the operator needs.
   A sender that checks certificates against public roots (most shops and
   repositories) needs a certificate of the operator (`config/tls`,
   `flowctl edge-reload`) that contains both names; senders that trust the
   CA of the installation work with its own certificate.

## Consequences

- A workflow of the standalone delivery can start on a webhook of a system
  outside, with the signature profiles of ADR 0090.
- One more process (256 MB limit), one more network pair, and one more
  name in the edge certificate when the operator sets it.
- An operator certificate without the second name breaks the webhook name
  only; the console keeps working.
- flow-doctor knows two named exceptions to its network rule; each is
  bound to one provider, one label and one role.

## Alternatives considered

- **A path under the console host** - rejected, see Context.
- **The receiver with its own published port and TLS** - rejected: a
  second published port, a second TLS configuration and certificate
  handling beside the edge, and no shared rate limit.
- **The edge on the receiver's provider network** - rejected: the edge
  would sit next to the listeners of flow-ingress and flow-egress there.

## Open

- `mtls` hooks need TLS passthrough by name at the edge (`ssl_preread`) and
  the TLS listener of the receiver; not built.
- ~~The add-on has no receiver yet~~: ADR 0207, through flow-hook-relay
  behind the core's proxy.

## References

- ADR 0090, ADR 0110, ADR 0121, ADR 0199
- `editions/standalone/edge/nginx.conf`, `editions/standalone/flowctl`
  (`hooks`), `packages/flow-services/src/papaia_flow_services/doctor.py`
