---
adr: 0053
title: Secret hand-over to the provider through flow-ingress, sealed; egress to connection hosts
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
supersedes: null
superseded_by: null
---

## Context

SE-93, P-41, OP-85, AR-57: a connection secret goes only to the provider the
connection is bound to, only to trust levels `platform` and `operator`, and
only when the provider's egress is enforced through `flow-egress`. The
worker passes a one-time reference (30 s, bound to execution and provider
certificate) and never sees the value; B-19 asks that no secret is in a file
or log of a provider or worker. SE-93 has the provider redeem "over its own
mTLS channel at `flow-control`". Providers have no network path to
flow-control by design (ADR 0038, `flow-doctor`); their only way into Flow is
flow-ingress. ADR 0052 left the channel open; until now no secret left
flow-control.

T-06, SE-23, SE-33: a provider reaches only the hosts of its connections;
`flow-egress` had a static target list per provider.

## Decision

**No new path from providers to flow-control.** The provider redeems at
flow-ingress, over the mTLS channel it already uses, with the signed-delivery
profile like every request with a body. flow-ingress relays the request to
flow-control on the command listener, with its own service client
certificate `service/ingress`, on a network of its own (`flow-redeem`: only
flow-ingress and flow-control). The redemption route accepts only
`service/ingress`; the commands accept only `service/api` as before.

**flow-ingress never sees a value.** The provider creates an ephemeral X25519
key per redemption and signs `(reference, public key)` with the key of its
provider certificate (ECDSA P-256, SHA-256). flow-ingress forwards that
request together with the client certificate of the TLS session. flow-control
does not take the identity the relay names: it checks the certificate itself
(issued by the provider CA, in its validity, not revoked, exactly one DNS name
of a provider), verifies the signature, and seals the values to the ephemeral
key (X25519, HKDF-SHA256 with reference and provider in salt and info,
AES-256-GCM with reference and provider as associated data). A relay that
swaps the key breaks the signature; a relay that replays a request gets a
spent reference and a ciphertext it cannot open. Only `cryptography`, already
a dependency, is used.

**The reference** (`flow_secrets.references`, only its SHA-256 stored) is
issued at the claim when the step has a connection with secrets and the
provider is eligible: trust `platform` or `operator`, accepted, and listed
in the configuration of `flow-egress` (`FLOW_EGRESS_CONFIG`; `flow-doctor`
checks the networks behind that list). It is bound to run, step, fence,
connection and provider, valid 30 s, and spent by its first redemption,
also a refused one (a foreign certificate burns it). At the redemption
flow-control checks again that the connection is in force and bound to that
provider and that the provider is still accepted and eligible.

**Evidence.** Every redemption, delivered or refused, is an entry of the
governance chain (`secret.delivered`, `secret.refused`: connection, provider,
run, step, secret names, a prefix of the reference hash; never a value) and,
when the reference is known, a row of the step's access log (scope
`secret:<connection>`, allow or deny with the reason). flow-ingress answers
with `cache-control: no-store` and keeps nothing.

**Provider side.** The contract changes: `Connection` in an action call
carries `name` and `secret_ref`, never `secrets`; the flow side gains
`POST /secret-redemptions`. The toolkit redeems the reference before the
handler runs (`SecretRedeemer`), hands the values to the handler in memory
for this one call, scrubs them from the answer, and does not remember the
redemption under the idempotency key (a new attempt brings a new reference).
A failed redemption answers `auth` (refused) or `retryable` (transport).

**Egress to connection hosts (T-06).** flow-control publishes
`{"<provider>": ["host:port", ...]}` of the approved connections
(`FLOW_EGRESS_TARGETS`, port 443 when none is given) on a volume that
flow-egress mounts read-only. flow-egress allows a CONNECT target from its
static list or from that file for the provider; the file is read again on
change; a missing or broken file adds nothing. Address checks and pinning
are unchanged.

## Consequences

* The spec text of SE-93 ("at flow-control") is met in substance, not in
  wording: spec change 33.
* flow-ingress gains a client certificate and a route to flow-control; a
  compromised flow-ingress can ask for redemptions but gets only sealed
  answers and spends references.
* Operators that add a provider must list it in the `flow-egress`
  configuration before it can receive a secret.

## Open

* Trigger providers with a standing connection (SE-93: fetch the secret at
  every connection setup) need a reference outside a step claim; no shipped
  trigger provider has a secret yet.
* P-09 (dwell time on the provider) is the toolkit's in-memory use per call;
  a check in the conformance suite follows with the database providers (M4).
* Host from an imported OpenAPI document (T-06, last case) arrives with the
  `http` provider (M4).
