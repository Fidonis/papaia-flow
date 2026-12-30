---
adr: 0231
title: One action enrols the provider of an add-on
status: Proposed
date: 2026-12-30
deciders:
  - WilhelmSebastian
tags:
  - providers
  - deployment
  - security
  - addon
supersedes: null
superseded_by: null
---

# ADR 0231: One action enrols the provider of an add-on

> Completes ADR 0079 (template) and ADR 0101 (network of an add-on's
> provider): what lies between the network and the first call.

## Context

An add-on can bring a provider, and Flow owns its network. The provider also
needs a certificate of the Flow CA (SE-91), the CAs of its callers and of
flow-ingress, and a signing key whose public half is registered. The CA lies in
the volume `flow-pki`; `flow-pki-init` issues only for the shipped providers
and the link bridge. An operator had to run `flow-pki` by hand in a container
with the volume that holds the CA key, rename the files, change their owner
and do it again every 90 days (P-35). The template lacked the settings for
flow-ingress, named every service `provider`, and an action had no way to the
client the runtime makes.

An action of the core (`papaia-ctl addon run <add-on> <action>`) takes no
arguments: the manifest fixes them. What the operator chooses has to come from
the `.env` of the add-on.

## Decision

1. **One action, `enrol-provider`,** of the add-on papaia-flow. It runs
   `flow-provider-enrol` for the names in `PAPAIA_FLOW_ENROL_PROVIDERS` and
   writes `<PAPAIA_FLOW_PROVIDER_DIR>/<name>/` with exactly the files the
   template reads: `provider.pem`, `provider.key`, `worker-ca.pem`,
   `service-ca.pem`, `signing.key`. The directory has mode 0700, the keys 0600,
   all for uid 10001.
2. **The CA key stays.** The container mounts four files of the volume
   read-only, the key of the provider intermediate and three certificates, and
   has no network. The root key and the keys that issue workers and services
   are not in it. It writes no key but those of the provider.
3. **Refusals, before anything is written:**
   - a provider Flow ships, or the one of the link bridge;
   - a name that is not in the list `flow-provider-networks` wrote: no network
     of its own, no certificate;
   - a target in or above a Docker volume, the root of a file system, the
     folder with the configuration of the add-ons, or that of papaia-flow,
     which Flow's services mount and could read. The source of the mount is
     taken from the kernel (`mountinfo`), so a link on the host does not hide
     it, and the volume of the CA is known by its own mount, also when its
     driver options put it elsewhere;
   - a folder of the provider's name that holds anything but the files of an
     earlier run, or a signing key that is none. It is handed to another user,
     so it is looked at before owner or mode change;
   - a target its group or others may write. It is refused and not tightened,
     since it is the operator's; the folder of the provider in it is
     tightened.
   Links below the target are never followed; files are replaced by rename. A
   lock on the target lets one run write at a time.
4. **A run renews.** Every run issues a new certificate and key for every name
   on the list and prints the serial. The signing
   key is made once and kept, so a renewal needs no new registration, and a
   vendor may bring a key of their own.
5. **Root with two capabilities.** The CA key is root's, the target belongs to
   the operator and the files to uid 10001: `DAC_OVERRIDE` and `CHOWN`, listed
   as a deviation in `deploy/images/images.toml`. `FOWNER` is not needed.
6. **flow-doctor announces the end.** It reads the certificate in the
   provider's container and warns 14 days before the end, after it, when it
   cannot read it, and when the file is newer than the running process, which
   read the one before. It looks at providers of add-ons only.
7. **Template and SDK.** The compose file sets `FLOW_INGRESS_URL`,
   `FLOW_SERVICE_CA`, `FLOW_SIGNING_KEY` and `NO_PROXY: flow-ingress`, and names
   the service `provider-<name>`, the host of the endpoint. The runtime sets
   `provider.flow`, the client of flow-ingress, for actions that upload or
   fetch artifacts.

## Consequences

- From `flow provider init` to the first call every step is a command on the
  host; none runs inside a container of Flow.
- The signing key is made in a container of Flow, not by the vendor. Flow keeps
  no copy. A vendor who wants Flow never to have seen it writes it with
  `keygen` first.
- uid 10001 is also the user of Flow's services. What keeps the key from them
  is that none of them mounts the directory; hence the refusals of point 3.
- Every provider on the list has to be started again after a run. Taking a
  name off the list withdraws nothing: a certificate stays valid until its end
  or until `flow-pki revoke`, also the one before a renewal.
- Provider add-ons made from an earlier template keep their service name; they
  add the settings and keep the endpoint they registered.
- Open: secrets of connections are handed only to providers in the egress
  configuration flow-control reads, which is the one of the bundle
  (Fidonis/papaia-flow#254); the certificates of the shipped services have no
  renewal of their own (Fidonis/papaia-flow#253).

## Alternatives considered

- **Certificates of the platform PKI** - rejected: the workers would have to
  trust a second CA for providers.
- **A runbook for `flow-pki`** - rejected: every operator would work by hand
  in a container that holds the CA key.
- **flow-pki-init issues for these providers too** - rejected: the files would
  lie in a volume of Flow that another add-on would have to mount.
- **Every provider with a network, without a list of names** - rejected: a run
  for one new provider would renew all the others, and each of them then has
  to be restarted.
- **The provider asks Flow for its certificate over the network** - rejected
  for now: a listener that issues certificates and a first secret for it are
  more to protect than a directory on the host.

## References

- OP-107, OP-108, SE-91, P-35; ADR 0034, ADR 0079, ADR 0101, ADR 0229
- Fidonis/papaia-flow#247
- `packages/flow-services/src/papaia_flow_services/provider_enrol.py`,
  `deploy/papaia-addon/README.md`, `docs/providers/handbook.md`
