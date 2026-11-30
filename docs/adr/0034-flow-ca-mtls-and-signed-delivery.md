---
adr: 0034
title: Flow CA, mTLS between the services and signed delivery
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - security
  - contract
  - services
supersedes: null
superseded_by: null
---

## Context

SE-91 makes (a) mTLS with a certificate of the Flow CA and (c) signed
delivery after the Standard Webhooks profile mandatory; `external` providers
sign only asymmetrically (`v1a`). OP-114 and P-35 fix the CA layout (offline
root, separate intermediates for providers and workers with name
constraints), the lifetime (90 days, renewal after two thirds) and that the
keys come through the `KeyProvider` and never into a restore point. B-16 and
T-64/T-67 require that a provider certificate is refused on the worker
protocol and a worker certificate at the provider endpoints, and that a
revocation holds while `flow-control` is unreachable. The client decided
that SE-91 is implemented in WP8 and that the Flow side is not reachable
without it outside the internal network.

## Decision

- Dependency `cryptography` (Apache-2.0 OR BSD-3-Clause, policy 4.7) for the
  CA and ed25519. TLS itself is the standard library `ssl` module.
- `papaia_flow_contract.pki`: root, intermediates `provider`, `worker`
  (name constraints `provider.flow.internal`, `worker.flow.internal`) and
  `service` (server certificates of the Flow services). Identities are DNS
  names: `<id>.provider.flow.internal` is `provider/<id>`,
  `<id>.<pool>.worker.flow.internal` is `worker/<pool>/<id>`. EC P-256 keys;
  leaves 90 days, `needs_renewal` after two thirds. Keys through a
  `KeyStore` (directory with mode 0600 outside every backup); the database
  holds no key.
- `papaia_flow_contract.tls`: TLS 1.3 only; every listener trusts exactly one
  intermediate for client certificates (`VERIFY_X509_PARTIAL_CHAIN`), so the
  handshake already refuses a certificate of the other kind or of a foreign
  CA. uvicorn does not pass the client certificate to the application;
  `MTLSProtocol` (a subclass of its h11 protocol) adds it as the ASGI `tls`
  extension. `RequirePeer` checks kind, expiry and revocation on every
  request, so a revocation also ends long-lived connections; the revocation
  list is a local file of serials written atomically, re-read on change,
  kept when it disappears, and fail-closed before the first read.
- `papaia_flow_contract.signing`: `v1` (HMAC-SHA256, secret ≥ 32 bytes) and
  `v1a` (ed25519) over `<id>.<timestamp>.<body>`; window 300 s (P-17);
  several signatures per header for key rotation; `asymmetric_only` for
  `external`. The replay lock (P-28) is the caller's: a table of delivery
  ids per provider for 24 h at `flow-ingress`.

## Consequences

- **Positive**: role separation is enforced twice, by the trust anchor of
  the listener and by the identity check; no listener with a database
  connection accepts a connection without a Flow certificate.
- **Negative**: own code on top of uvicorn's protocol class; a uvicorn update
  is checked by the TLS tests (`packages/flow-contract/tests/test_tls.py`).
- A CRL or OCSP is not used; the serial list is simpler to distribute and
  works offline.

## References

- Specification: SE-91, OP-13, OP-114, P-17, P-28, P-35, B-16, T-39, T-64,
  T-67
- ADR 0012, ADR 0019, ADR 0031
