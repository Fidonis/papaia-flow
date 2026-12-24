---
adr: 0198
title: The link bridge trusts the platform CA inside the installation
status: Accepted
date: 2026-12-19
deciders:
  - WilhelmSebastian
tags:
  - security
  - links
  - suite
supersedes: []
superseded_by: null
---

# ADR 0198: The link bridge trusts the platform CA inside the installation

> Amends ADR 0115 (the link bridge calls the declared addresses) and ADR
> 0196 (a run token is sent to the target of a confirmed pairing).
> Requirements SE-93, OP-108; Fidonis/papaia-flow#71.

## Context

The link bridge sends a person's run token only over TLS (ADR 0115). The core
now publishes the search over the collections of the knowledge base behind a
TLS bridge, `https://qdrant-mcp-tls:8443/mcp`, with a server certificate of
the platform PKI for the name `qdrant-mcp-tls` (Fidonis/papaia#878). The
bridge checked every certificate against the public trust store of its
image. The platform CA is in none, so every call to that address failed the
check, and the failure reached the step as `retryable` "not connected": a
step that could never succeed was retried.

Flow already receives the suite PKI: the core hands every add-on
`PAPAIA_PKI_DIR`, whose `ca-bundle.crt` holds every CA the services of the
installation trust (the active CA and, during a change of CA, the staged or
retired one). The core also copies the CA of the TLS bridge to
`personal-settings/module-ca/qdrant.collections.pem`. That folder is the trust
store of the personal area, which trusts no platform CA under `standard`; it
belongs to the core, and the bundle mounts nothing of it (ADR 0184).

## Decision

1. **Inside means one service name.** An `https` address whose host is a
   single service name (a letter, then letters, digits and `-`; no dot, no
   address in any notation) is inside the installation. The platform PKI
   issues certificates for exactly such names. Every other address, a dotted
   name above all, keeps the public trust store as before.
2. **Inside, the platform CA and nothing else.** The bridge calls an address
   inside with a client whose only trust anchors are the certificates of
   `FLOW_LINK_PLATFORM_CA`, the host name checked. The add-on mounts
   `$PAPAIA_PKI_DIR/ca-bundle.crt` read-only for it and sets the setting only
   while `PAPAIA_PKI_DIR` is set; no other file of the PKI and nothing of
   `personal-settings/` is mounted. The trust store of the image and
   `SSL_CERT_FILE` are not changed, so no other address of the bridge and no
   other process trusts the platform CA through this decision.
3. **Fail closed.** No setting, or a file that holds no CA certificate
   (missing, empty, broken, or a directory Docker made for a file that was not
   there): the bridge starts, logs the reason once, and an action whose
   address is inside gets no call. It fails with `permanent` and a message
   starting `tls:` that names the host and the setting; nothing was sent.
4. **A refused certificate is a TLS error.** A handshake that fails the
   certificate check ends the step with `permanent` and a message starting
   `tls:` that names the host, for tool servers and REST addresses alike. The
   handshake ends before the request, so the token never left. A connection
   that is refused or lost stays `retryable`.
5. **The bridge reads the bundle at start.** After `papaia-ctl pki rotate-ca`
   or a renewal of the CA, restart `provider-link`, as for the other services
   that do not watch `generation`.
6. **The network path: the core service joins the network of the bridge**
   (amendment of 2026-12-20). The bridge keeps exactly one network
   (`flow-p-link`, OP-86); the core attaches `qdrant-mcp-tls` to it, and the
   bridge calls that service directly instead of through `flow-egress`:
   - The add-on names the network `${PAPAIA_PROJECT:-papaia}-papaia-flow-p-link`,
     so the core finds it without knowing the add-on's compose project. The
     core attaches `qdrant-mcp-tls` and nothing else to it, while the pairing
     counts.
   - `provider-link` sets `NO_PROXY: qdrant-mcp-tls`. `HTTPS_PROXY` stays, so
     every other address leaves through `flow-egress` as before (ADR 0118);
     the call inside still needs the platform CA (decisions 2 to 4).
   - `flow-doctor` allows, on the network of Flow's own provider `link` only,
     members whose compose service label is `qdrant-mcp-tls` and whose compose
     project is not Flow's. A container that only carries the name, the same
     service on any other provider network, or any other member is still an
     error.
   - The subnet moves from `<base>.60.0/24` to `<base>.61.0/24` (flow-egress at
     `<base>.61.10`, the bridge at `<base>.61.21`). `addon upgrade` runs
     `docker compose up --remove-orphans`, which creates the named network
     before it removes the unnamed one; on the old range Docker refuses it
     ("Pool overlaps") and the bridge, flow-egress, the worker and the
     ingress stay down. With a new range the upgrade creates the new network,
     moves the containers and removes the old network; `addon rollback` does
     the same the other way round.
   - The name `qdrant-mcp-tls` is a fixed service name of the core, not an
     entry of the catalog the bundle picks (FLO-26-A5): the static test spares
     exactly this token and still refuses every other mention.

## Consequences

- With the pairing `flow-engine` → `mcp-qdrant` (ADR 0196) and the TLS bridge
  of the core, a step of the entry `qdrant.collections` passes the
  certificate check with the run token.
- An add-on whose action names an internal `https` address with a certificate
  of another CA no longer passes. Inside the installation the platform PKI is
  the only issuer (core ADR 0019).
- The network path (decision 6) needs the core to attach `qdrant-mcp-tls` to
  `${PAPAIA_PROJECT:-papaia}-papaia-flow-p-link`. Until it does, the call
  inside finds no host and stays `retryable`.
- `qdrant-mcp-tls` sees the bridge, flow-egress, the worker and the ingress on
  that network. It only answers; the worker and the ingress speak mTLS with the
  Flow CA (ADR 0036), and the bridge checks its certificate against the
  platform CA.
- An operator firewall or address plan that names `<base>.60.0/24` follows the
  move to `<base>.61.0/24`.

## Alternatives considered

- **Mount `personal-settings/module-ca/qdrant.collections.pem`.** Rejected:
  the folder is the personal area's and the core removes every file it did
  not write there; ADR 0184 keeps the bundle out of it, and a static test
  holds that. The file is a copy of the same CA the bundle carries.
- **Point `SSL_CERT_FILE` at the bundle.** Rejected: it would replace the
  public trust store for every address of the process, and the stream client
  to `flow-ingress` and dotted names would trust the platform CA as well.
- **Add the platform CA to the public trust store.** Rejected: an address
  inside would also pass with a certificate of any public CA for that name.
- **Request a certificate directory under `pki:` for the bridge.** Rejected
  for now: the core writes a directory only with a server or client
  certificate, and the bridge needs neither; the bundle is the same file.

- **A second network for the bridge (Flow's app network).** Rejected:
  `flow-doctor` allows a provider exactly one network (OP-86), and the app
  network holds the core's services that the bridge must not reach.
- **Route the call through `flow-egress` and the exit of the platform.**
  Rejected: neither reaches Flow's app network, and the exit of the platform
  is for addresses outside the installation.
- **Keep the subnet `<base>.60.0/24` and name the network.** Rejected: plain
  `addon upgrade` fails with an overlapping range (decision 6).

## References

- ADR 0115, ADR 0118, ADR 0184, ADR 0196
- Core: Fidonis/papaia#878 (ADR 0048 decision 14 of the core), docs/pki.md of
  the core

## Addendum (2026-12-24): the ingester's bridge

The core serves the ingester's tool server behind a bridge of its own
(Fidonis/papaia#868): the catalog entry `qdrant.ingest` names
`https://qdrant-ingest-tls:8443/mcp`, and the core attaches
`qdrant-ingest-tls` to `flow-p-link` while the pairing of `flow-engine` with
`mcp-qdrant-ingest` counts. Decision 6 holds for both bridges: `provider-link`
sets `NO_PROXY: qdrant-mcp-tls,qdrant-ingest-tls`, and `flow-doctor` accepts a
member of another project with one of these two compose service labels, on the
network of Flow's own provider `link` only. Both names are fixed service names
of the core, not entries of the catalog the bundle picks (FLO-26-A5): the
static test spares exactly these two and still refuses every other mention. The
trust rules of decisions 2 to 4 already cover any single service name.
