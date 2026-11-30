---
adr: 0131
title: Webhook bodies, protected hosts and the exit of the platform
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - network
  - security
  - suite
supersedes: null
superseded_by: null
---

# ADR 0131: Webhook bodies, protected hosts and the exit of the platform

> Changes ADR 0090 in one point (the limit of a webhook body per hook) and
> ADR 0021 in one point (flow-egress is the only exit of Flow, but inside the
> platform no longer the last one).

## Context

- A hook could raise its body limit to 25 MiB (ADR 0090). The platform
  requires one bound for inbound events: a body above 1 MiB is refused with
  `413` and starts nothing (FLO-56-A1).
- The platform keeps a list of protected source systems, for example the
  database of the ERP (`security/protected-hosts.yaml`). No module may reach
  such a system directly, whatever its own lists say (OPS-23-A4).
- The platform has one exit, `papaia-egress`. A module reaches the outside
  only through it (FLO-56-A2). Until now flow-egress had a network with a
  route out of its own.
- The surfaces of Flow answered without a content policy (FLO-56-A6).

## Decision

1. **Webhook body.** `max_body_bytes` of a hook is at most 1 MiB; a hook
   only lowers the limit. A subscription that asks for more is refused. The
   claim-check of ADR 0090 stays for bodies between the envelope and 1 MiB.
2. **Protected hosts.** flow-control and flow-egress read the list of the
   platform (`FLOW_PROTECTED_HOSTS`, the directory mounted read-only, looked
   at again after at most five seconds). It wins over every list of Flow, at
   three places:
   - a connection that names a protected host, by name, by address or by an
     address the name resolves to, is refused when it is saved
     (`FLOW-PROTECTED-HOST`, class `protected_host`), with the governance
     row `connection.protected_host_denied` (host, entry, person);
   - the targets flow-control publishes for flow-egress leave protected
     hosts out, so a connection approved before its host was listed is
     closed with the next round;
   - flow-egress refuses a protected target before every connection, by
     name and by every resolved address, also IPv4 addresses carried in
     IPv6, with `403`, the header `X-Papaia-Error: protected_host` and a log
     line with the event `protected_host_denied`.

   The file is validated as a whole (unknown fields, wildcards and malformed
   entries refuse it). A configured list that is missing, unreadable or
   malformed protects everything until it is repaired. Without the setting
   (an installation outside the platform) nothing is listed.
3. **Chain to the exit of the platform.** With `FLOW_EGRESS_UPSTREAM`
   (`host:port`) flow-egress opens no target itself. After its own checks
   (target list of the provider, blocked ranges, protected hosts) it asks
   the upstream exit for a tunnel (`CONNECT`) to the name, for `CONNECT`
   requests and for target-bound forwards alike, and passes a correlation id
   (`X-Papaia-Correlation-Id`, taken from the caller when valid). The exit
   compares the name with its own allow list, resolves it and pins the
   address; a name that does not resolve on the internal network of
   flow-egress is judged there. A refusal reaches the caller as `403` with
   the class the exit names. In the add-on bundle the former outside
   network of flow-egress is the internal network
   `${PAPAIA_PROJECT}-papaia-flow-egress`, declared as `networks.egress` in
   the manifest (add-on API generation 7) with an empty allow list.
4. **Content policy.** Every answer of flow-api and of the webhook receiver
   carries `Content-Security-Policy: default-src 'none'; frame-ancestors
   'none'; base-uri 'none'; form-action 'none'`, `X-Content-Type-Options:
   nosniff` and `Referrer-Policy: no-referrer`, set around the whole
   application, so also on the answer to a failed handler and replacing
   what a handler set.

## Consequences

- **Positive**: one bound for webhook bodies; a source system of the
  platform is closed for Flow at save time, at publish time and at call
  time; in the platform no network of flow-egress has a route out.
- **Negative**: a hook that took more than 1 MiB is refused after the
  upgrade until its limit is lowered. In the platform every outside target
  of a connection and of the SIEM export must also be on the allow list of
  the exit; the declaration in the manifest is static, so the operator adds
  the hosts there.
- A list of protected hosts that the Flow user (uid 10001) cannot read
  closes every outbound connection of Flow. This is intended.

## Open points

- The platform offers no interface yet through which a module hands its
  run-time list ("outbound targets") to the exit. Until it does, the hosts
  of approved connections are added to `networks.egress.allow` by the
  operator.
- The administration page for outbound targets and the state "blocked:
  protected system" of a connection belong to the console.
- The network shared with the reverse proxy of the platform
  (`${PAPAIA_PROJECT}-papaia-flow-net`) is not internal; flow-api and the
  identity link are on it. Closing it belongs to the platform.

## References

- FLO-56-A1, FLO-56-A2, FLO-56-A6; OPS-23-A4; OPS-07
- ADR 0021, ADR 0090, ADR 0098
- OWASP, Server-Side Request Forgery Prevention Cheat Sheet
- W3C, Content Security Policy Level 3
