---
adr: 0229
title: The provider of an add-on may have one network to its own services
status: Proposed
date: 2026-12-30
deciders:
  - WilhelmSebastian
tags:
  - providers
  - deployment
  - network
  - addon
supersedes: null
superseded_by: null
---

# ADR 0229: The provider of an add-on may have one network to its own services

> Amends decision 6 of ADR 0101 (a provider of an add-on is on exactly one
> network) and point 6 of ADR 0199 (any other second network is an error).
> The two named exceptions of shipped providers (ADR 0199, ADR 0200) are
> unchanged.

## Context

A provider that an add-on brings joins the network Flow owns for it
(ADR 0101), and `flow-doctor` allowed it exactly that one. An add-on that
keeps its state in a database of its own could not let its provider reach it:
every second network was an error. The two ways around it are worse. The
database on the provider's first network would stand next to `flow-worker`,
`flow-ingress` and `flow-egress`. A second service in front of the database
is as unreachable as the database.

The first network is safe because Flow writes it. A second one is written by
the add-on, so nothing about it can be assumed: not who is on it, not its
driver, not its gateway.

## Decision

1. **One second network, named by its label.** A provider of another compose
   project may have, beside the network Flow owns, one network that carries
   the label `de.fidonis.flow.network` with the **name of this provider** as
   its value. No label, another provider's name or the label value of a
   shipped exception (`notice`, `hooks`) opens nothing. The label never
   replaces the first network. A third network is an error.
2. **The label only opens the check.** `flow-doctor` then requires of the
   network:
   - `internal`, gateway mode `isolated` for IPv4, as every provider network;
   - gateway mode `isolated` for IPv6 as well when IPv6 is on;
   - the driver `bridge`, and no named bridge of the host
     (`com.docker.network.bridge.name`): another driver or a bridge that
     exists already may hold an interface to the outside that `internal` does
     not show.
3. **Only the add-on's own project is on it.** Every other member must be a
   running container of the provider's own compose project. Members are
   compared by container id with what Docker lists for that project, so a
   member that cannot be attributed is refused, and so is every member when
   the provider has no compose project.
   - Containers of Flow are errors here whatever role they carry, also
     `flow-worker`, `flow-ingress` and `flow-egress`: Flow has the first
     network for that.
   - Containers of the core and of other add-ons are errors.
   - A second provider is an error, also one of the same project: providers
     do not reach each other (SE-96).
4. **A neighbour with a leg outside is named.** A service of the add-on may
   well stand on this network and on another one, such as the web
   application behind the platform's proxy. Docker routes nothing between
   the two, but the service could pass calls on. `flow-doctor` follows the
   networks of the add-on from the second one over its running containers. A
   network leads outside when it misses a rule of point 2 (not internal, an
   address of the Docker host, another driver, a named bridge) or holds
   containers of other projects. The container that stands on it is named in
   a warning, also when it is several networks away. It is no error: the
   operator decides whether to trust that service. The report then says
   "network rules met; egress depends on the neighbours named below" and not
   "egress enforced", which nobody could promise there.
5. **The way out does not change.** The provider still leaves only through
   `flow-egress` and the exit of the platform. The default-route check covers
   all its networks.

## Consequences

- An add-on can keep its state in a database of its own, and its provider
  reaches it directly, without a port, a route or a Flow service on the way.
- Flow neither creates nor lists the network; the add-on's compose file
  does. `flow-provider-networks` is unchanged.
- `flow-doctor` checks when it runs. A container that joins later is found at
  the next run, as on every other provider network.
- Not seen by the check, here and on every provider network: a container that
  shares the network namespace of a member (`network_mode: container:...`),
  because Docker does not list it as a member. Whoever can start such a
  container, or give one the project label with `docker run`, already
  controls Docker on the host.
- That core containers and other add-ons stay off the network relies on
  add-ons having compose projects of their own. The core sees to it: its
  installer refuses an add-on whose project is the core's or another
  add-on's. Whoever starts an add-on past the installer loses that. As a
  second line `flow-doctor` refuses the second network to a provider in Flow's
  project, and in the core's where the names of Flow's app network or of the
  provider's first network tell it.
- A container or network that vanishes during the check is looked at once
  more; then the check fails.

## Alternatives considered

- **State without a database in the provider** - rejected: it moves the
  problem to a service the provider cannot reach either.
- **The database on the provider's first network** - rejected: a service that
  is no provider would stand next to the listeners of flow-ingress and
  flow-egress.
- **Flow creates the second network too** - rejected: Flow would have to know
  and restart for a network none of its containers may join.
- **A fixed label value for all add-ons** - rejected: the label would not say
  for whom the network is, and a provider that joins another provider's
  network by mistake would pass the first check.
- **Any network of the add-on's project without a label** - rejected: the
  exception should be written down by whoever ships the provider, not follow
  from a compose file by accident.
- **An error for a neighbour with a leg outside** - rejected: the usual
  add-on has one service that serves people and uses the same database; it
  would fail every one of them.

## References

- OP-108, SE-96, T-68, B-15; ADR 0038, ADR 0101, ADR 0199, ADR 0200
- Fidonis/papaia-flow#245
- `packages/flow-services/src/papaia_flow_services/doctor.py`,
  `docs/providers/handbook.md`
