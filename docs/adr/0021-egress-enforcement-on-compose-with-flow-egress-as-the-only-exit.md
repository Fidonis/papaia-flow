---
adr: 0021
title: Egress enforcement on Compose with flow-egress as the only exit
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - network
  - security
supersedes: null
superseded_by: null
---

# 0021. Egress enforcement on Compose with flow-egress as the only exit

## Context

Providers and workers must reach external targets only through the forward proxy `flow-egress` (F4, OP-86). How to enforce this on a Compose host is decided by spike (g).

## Decision

- Providers and workers live in `internal` networks without a default route; `flow-egress` is the only container with a leg to the outside, with a target list per provider and step type.
- The concrete proxy technique and the handling of raw protocols are recorded here after spike (g). Without working enforcement, no `external` provider starts and `doctor` reports an error.

## Consequences

- **Positive**: one auditable exit.
- **Negative**: raw protocols need proxy support.

## References

- Specification: OP-86; SE-33, SE-93; B-15; T-68; ENTSCHEIDUNGEN B4; M0 (g)

## Spike result (M0)

Measured in spike (g), record [MP-g](../m0/MP-g.md). Status stays Proposed
until the open rows of MP-g (daemon and host restart, Linux reference host)
are measured.

- **Technique.** `flow-egress` is Flow's own forward proxy: HTTP via `CONNECT`
  with a host:port list per provider, every other TCP protocol via one
  target-bound forward per approved connection, no UDP. Listeners are bound to
  the proxy's address in the provider's network, so the network identifies the
  provider. Targets are resolved, checked against blocked ranges (loopback,
  link-local incl. 169.254.169.254, IPv6 ULA and link-local, IPv4-mapped,
  provider subnets) and pinned. Target lists are the intersection of the
  manifest's declared egress and the approved connections.
- **Networks.** Each provider network is `internal: true` **and** uses the
  bridge option `com.docker.network.bridge.gateway_mode_ipv4: isolated`
  (plus `_ipv6`). `internal` alone leaves the Docker host reachable on the
  network's gateway address (measured).
- **Raw protocols.** PostgreSQL, SMB, SFTP, MQTT, Modbus TCP and IMAP worked
  through target-bound forwards; HTTP through `CONNECT`.
- **doctor.** Errors (not warnings) for: `flow-egress` not running, more than
  one network, network not internal, gateway mode not isolated, foreign
  network members, IPv4/IPv6 default route. An `external` provider is not
  activated while any of these concerns it.

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
