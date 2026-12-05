---
adr: 0128
title: Internal TLS from the suite PKI
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - security
  - tls
  - deployment
  - suite
supersedes: null
superseded_by: null
---

# ADR 0128: Internal TLS from the suite PKI

## Context

The security profile `kritis` asks for TLS on every internal link. Flow's
own CA (ADR 0034) secures the links between its services, providers and
workers with identities per role, but the links to its PostgreSQL ran
without TLS, and the relay for other modules (ADR 0127) had no certificate
other modules trust. The suite settled on one internal PKI per installation,
run by the core (contract `papaia.platform-pki/1`, Studio ADR-0073, proposal
CORE-P02): `<PAPAIA_PKI_DIR>/<module>/<service>/{ca.crt, tls.crt, tls.key,
client.crt, client.key, generation}`, one read-only mount per service, an
enterprise CA or externally issued files through the same paths.

## Decision

1. **Consumer only.** Flow consumes the contract and issues none of its
   files; it brings no CA of its own for these links. `PAPAIA_PKI_DIR` unset
   or empty: nothing changes. Edge certificates at the reverse proxy are
   untouched. Flow's own CA keeps the provider and worker identities
   (ADR 0034), which the contract's one-CN-per-service does not express.
2. **Request.** `pki:` in `papaia-app.yaml`: `flow-db` (uid 999, server
   `flow-db`), `flow-control`, `flow-api`, `flow-ingress` (uid 10001, CA
   bundle only) and `flow-module-relay` (server `papaia-flow-api`).
3. **Database.** With the PKI, `flow-db` starts with `ssl=on`, TLS 1.3 only
   and a `pg_hba` that accepts network connections over TLS only
   (`hostnossl … reject`); the clients connect with
   `sslmode=verify-full&sslrootcert=/etc/papaia-flow/tls/ca.crt`. Without it
   the image's entrypoint runs unchanged.
4. **Relay.** With the PKI the relay for other modules listens with its
   server certificate (`https://papaia-flow-api:8080`); consumers verify it
   with `ca-bundle.crt`.
5. **Fail closed.** A service with `FLOW_SUITE_TLS_DIR` refuses to start when
   a file it needs is missing or unreadable.
6. **Rotation.** Each consumer watches `generation`: flow-db reloads its
   configuration (PostgreSQL rereads certificate, key and CA, open
   connections stay); flow-control, flow-api, flow-ingress and the relay
   drain and stop, and the restart policy starts them with the new files. A
   restart of the module by the producer works as well.

## Consequences

- **Positive**: the database links are encrypted and the server is
  authenticated under one CA per installation that an operator can replace
  by the company PKI; the relay can be used under `kritis`.
- **Negative**: a renewed CA bundle restarts the Flow processes.
- **Neutral**: client certificates towards the database are not used; the
  roles keep their passwords.

## Alternatives considered

- **Issuing the database certificates from Flow's own CA** — a second CA
  next to the suite's, with its own rotation and no enterprise CA path.
- **Reloading certificates inside the processes** — asyncpg builds its TLS
  context per pool; a drain and restart is simpler and already safe.

## References

- Contract `papaia.platform-pki/1`, Studio ADR-0073, CORE-P02; ADR 0034,
  ADR 0110, ADR 0127.
- Tests: `packages/flow-services/tests/test_suite_pki.py`,
  `deploy/tests/test_addon_static.py::test_internal_tls_comes_from_the_suite_pki_only`.
  A throw-away PostgreSQL 18.3 with the start script and a throw-away CA in
  the contract layout accepted asyncpg with `verify-full` over TLS 1.3,
  refused a connection without TLS (`pg_hba` reject) and reloaded after
  `generation` changed.

## Amendment (core 1.10.0): every request names a certificate

Item 2 requested `flow-control` and `flow-ingress` for the CA bundle only.
Core 1.10.0 writes the directory of a service only for a server or a client
certificate and refuses `papaia-ctl addon install` for an entry with
neither. Each entry now names what the service does with it:

- `flow-control` requests a client certificate. With `PAPAIA_MODE=suite` it
  presents it to the ingest of the platform audit (ADR 0132, item 5). It
  serves nothing with the suite PKI: its listeners keep Flow's own CA
  (ADR 0034).
- `flow-ingress` reads only `ca.crt` (`verify-full` towards flow-db) and
  serves with Flow's own CA. It requests a client certificate it never
  presents, the narrowest request that gets it the directory; the database
  checks passwords, not client certificates (Consequences).
- `flow-db`, `flow-api` and `flow-module-relay` keep their server
  certificates.

Test: `deploy/tests/test_addon_static.py::test_internal_tls_comes_from_the_suite_pki_only`.
