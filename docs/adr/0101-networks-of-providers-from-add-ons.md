---
adr: 0101
title: Flow owns the network of a provider that an add-on brings
status: Accepted
date: 2026-11-18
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

# ADR 0101: Flow owns the network of a provider that an add-on brings

> Amended by ADR 0229 on 2026-12-30: beside this network the provider may
> have one second, labelled network to services of its own add-on.

## Context

OP-108 lets add-ons bring provider containers and registration files. Part 2
(2.4.3) gives such a provider trust level `operator` and a network of its
own, and Flow's services join that network. SE-96 adds that every provider
has its own network and providers cannot call each other.

ADR 0079 left the wiring open. The template's add-on defined an internal
network, but nothing attached Flow to it, and the network had no isolated
gateway. `flow-doctor` reports a missing isolated gateway as an error.

The core (read only, `papaia/docs/architecture.md` § 6.2) offers two
mechanisms, and neither fits:

- `networks.attach` attaches core services only.
- `networks.join_addons` (addon_api 4) puts services of an add-on on the
  `app_network` of a required add-on. For Flow, that is the network shared
  with the reverse proxy, LibreChat and flow-api. A provider there could
  reach all of them.

What the core does offer: `papaia-ctl addon start <name>` applies every
`overrides/addons/docker-compose.<name>-<suffix>.override.yml`. This
includes files written by the operator.

## Decision

1. **Flow creates and owns the provider network.**
   - `flow-provider-networks` (in `papaia-flow-services`) reads Flow's
     bundle compose file and `egress.json`.
   - It takes `--provider <name>=<subnet>` once per provider.
   - It writes `docker-compose.papaia-flow-providers.override.yml`, which
     defines one network per provider:
     - named `${PAPAIA_PROJECT:-papaia}-flow-p-<name>`;
     - `internal`, gateway mode `isolated` for IPv4 and IPv6;
     - a fixed subnet.
   - The network's properties are therefore Flow's and not the add-on's.
2. **Only the peers join.**
   - `flow-worker`, `flow-poller`, `flow-ingress` and `flow-egress` join,
     and flow-egress gets the fixed address `.10`.
   - The override repeats each service's existing networks, because an
     override replaces the list.
   - `flow-control`, `flow-api` and the database never join (ADR 0038).
3. **Egress without targets.**
   - The tool writes the bundle's `egress.json` plus one listener per
     provider with no static target, and adds the subnet to
     `provider_subnets`. Other providers therefore cannot use the new
     network as a target.
   - The override mounts that file for flow-egress from the add-on's
     configuration directory.
   - Targets come only from approved connections (T-06, ADR 0053).
4. **Refusals.** The tool refuses:
   - a name that is not a provider name;
   - a public subnet, or a prefix outside /16 to /28;
   - a host address given as the subnet;
   - a network that exists already, which includes Flow's own `flow-p-*`;
   - overlapping subnets.

   It writes nothing when it refuses. Without any `--provider`, it removes
   the override.
5. **Template.**
   - The provider's compose file names the network as `external`.
   - `papaia-app.yaml` requires `addon_api: 4` with
     `addons: [papaia-flow]`, so the core starts Flow first.
   - `HTTPS_PROXY` comes from `PROVIDER_<NAME>_EGRESS_PROXY`.
6. **Doctor.**
   - `flow-doctor` checks every running container that carries the
     provider label, in any compose project, with the same checks as
     Flow's own providers.
   - Only containers of Flow's project count as flow-egress, worker,
     ingress or poller. A role label set by another project is ignored, and
     such a container on the network is an error.
   - A provider of another project must be labelled `operator`.
   - A network without a Flow peer gives a warning, because Flow cannot
     reach that provider.

## Consequences

- An add-on provider is reachable by Flow and by nothing else of the
  platform, without a change to the core.
- The operator runs one command per change of the provider list and starts
  Flow again. The command is documented in the bundle's README.
- `deploy/papaia-addon/README.md` describes the procedure. The registration
  (OP-108: `proposed` until approved, `retired` when the add-on goes) is
  unchanged.
- Open:
  - The core does not run the tool on `addon install`. A later core
    generation could let an add-on ask for "attach me to the providers of
    Flow" (OP-52). That is a proposal for the core, not a change here.
  - Marking the provider `retired` when its add-on is removed (OP-108,
    B-22) is not wired to the core's uninstall.
  - The Kubernetes chart (`extraProviders`) is not part of this decision.
  - The compose override has not been run against a live core in this
    change. The tests check the generated document and the doctor's
    rules, not a Docker host.

## Alternatives considered

- **`networks.join_addons` of the core.** Rejected. It puts the provider on
  Flow's shared app network (see Context).
- **Let the provider's add-on create the network.** Rejected. Isolation,
  subnet and the egress address would then depend on the customer's compose
  file. Flow would also have to name an external network that does not
  exist until that add-on starts, and then Flow does not start.

## References

- OP-52, OP-86, OP-108, SE-96, T-06, T-68, B-15; ADR 0021, ADR 0036,
  ADR 0038, ADR 0053, ADR 0074, ADR 0079
- `packages/flow-services/src/papaia_flow_services/provider_networks.py`
