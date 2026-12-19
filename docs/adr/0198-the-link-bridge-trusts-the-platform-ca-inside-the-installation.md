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

## Consequences

- With the pairing `flow-engine` → `mcp-qdrant` (ADR 0196) and the TLS bridge
  of the core, a step of the entry `qdrant.collections` passes the
  certificate check with the run token.
- An add-on whose action names an internal `https` address with a certificate
  of another CA no longer passes. Inside the installation the platform PKI is
  the only issuer (core ADR 0019).
- **Not decided here: the network path.** The link bridge is a provider with
  one network (`flow-p-link`) and leaves only through `flow-egress` to the exit
  of the platform. The core puts `qdrant-mcp-tls` on Flow's app network while
  the pairing counts; neither `flow-egress` nor the exit of the platform
  reaches that network. A way from the bridge to a service on Flow's app
  network needs its own decision, since `flow-doctor` allows a provider
  exactly one network (OP-86).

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

## References

- ADR 0115, ADR 0118, ADR 0184, ADR 0196
- Core: Fidonis/papaia#878 (ADR 0048 decision 14 of the core), docs/pki.md of
  the core
