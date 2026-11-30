---
adr: 0108
title: Connection secrets from the connection registry of the core
status: Proposed
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - secrets
  - connections
  - security
  - suite
supersedes: null
superseded_by: null
---

# ADR 0108: Connection secrets from the connection registry of the core

## Context

The core proposes a connection registry as an optional core profile
(papaia ADR 0021, proposed; registry `papaia-connect`). A person enters
an IMAP, CalDAV or database account there once, decides which services of the
platform may use it, and the registry hands its values only to a service,
only with that service's token, only for a named person, sealed to a key made
for that one call (HPKE after RFC 9180 with the hybrid post-quantum KEM
ML-KEM-1024 + P-384, HKDF-SHA384 and AES-256-GCM as `cryptography`
implements it; hand-over v3, with destination, nonce and expiry inside the
seal). The
registry lists `flow-control=flow` as an example service client.

Flow keeps the values of a connection in its built-in store (ADR 0051) or an
external store behind `SecretProvider` (SE-25). A person who uses a mailbox
both in Flow and in another module of the suite enters it twice. Flow is an
add-on: it must keep working, unchanged, in an installation without the
registry, and no other repository may have to change at the same time.

The registry trusts the service to name the person truthfully: whoever holds
the service token of `flow-control` can ask for the account of any person who
allowed the service `flow`. In Flow, an administrator creates connections, so
a link to "the account of person X" must not be something an administrator
can set up on X's behalf.

## Decision

1. **Opt-in driver.** `RegistrySecrets` (`papaia_flow_services.secret_store`)
   implements `SecretProvider` and wraps the built-in store. flow-control
   builds it only when `FLOW_CONNECT_URL` is set. Without the variable the
   built-in store is passed on as it is; nothing else changes.
2. **The link.** A connection uses the registry when the configuration of its
   version in force has `{"registry": {"account": "<id>", "person": "<subject>"}}`.
   `account` is 32 lower-case hex digits, `person` 1 to 255 characters; the
   connection is refused at creation otherwise (`FLOW-API-INVALID-REQUEST`).
   The link is part of the version, so a new link is a new version with its
   own approvals (ADR 0052). Connections without a link read from the
   built-in store as before.
3. **Consent of the owner.** Flow honours a link only if the person it names
   created the version in force (`created_by`) or approved it in its
   `data_owner` slot (`flow_api.connection_decisions`). Otherwise the read
   fails with "registry link without consent of its owner", and nothing is
   requested from the registry. Both columns hold `person_id`, which is the
   Keycloak user id (ADR 0069; flow-api writes `person_id`, and the subject
   only for a token without it). The registry takes the Keycloak subject as
   person. For a person token the two are the same value, so Flow compares the
   strings as they are.
4. **Target host.** The destination is taken from the sealed claims only,
   never from the clear part of the answer, which a party on the path could
   change. Flow delivers the values only if that host, after IDNA
   normalisation, lower case and without a final dot, is among the hosts of
   the connection with exactly its port (a host named without a port means
   443): the provider reaches only those (T-06), and the values of an account
   on another host would go to the wrong server. The destination must use
   TLS; plain text is accepted only with `FLOW_CONNECT_ALLOW_PLAINTEXT=true`,
   a development setting.
5. **Hand-over.** Per call flow-control makes a new hybrid key (ML-KEM-1024
   with P-384) and a random nonce and sends `POST /api/v1/use` with `person`,
   `account`, `public_key` and `client_nonce`, with a client-credentials token
   of `FLOW_CONNECT_CLIENT_ID` (default `flow-control`, secret
   `FLOW_CONNECT_CLIENT_SECRET`). Groups are not sent; the registry knows
   the person's memberships itself. The token comes from `FLOW_IDP_TOKEN_URL`,
   else from the token endpoint of `FLOW_OIDC_ISSUER`, and is reused until
   30 s before it ends; a 401 of the registry renews it once. The claims are
   opened with HPKE, the service name `flow` and the reference of the call in
   its info; account, person, service and the nonce must match the call, and
   the claims must be current (30 s skew). Towards an `https://` registry the
   client speaks TLS 1.3 only, with `FLOW_CONNECT_CA_FILE` and, for mutual
   TLS, `FLOW_CONNECT_CLIENT_CERT` and `FLOW_CONNECT_CLIENT_KEY`.
   Within one redemption (ADR 0053) names and values come from one hand-over
   (`one_redemption()`); nothing is held beyond it. An earlier draft held the
   values for 5 s in memory; the security review rejected that, as it kept
   credentials across redemptions and providers. The link (account and
   person) is not passed to the provider with the settings of the connection.
6. **No fallback for a linked connection (T-23).** An unreachable registry, a
   5xx answer or a failing service token is `SecretUnavailableError`; a
   refusal of the registry (403, 404, 409, 422), a missing name or values that
   do not open is `SecretError`. Neither reads the built-in store. papaia
   ADR 0012 keeps the module stores as the fallback "when no registry
   answers"; in Flow this holds per installation (no `FLOW_CONNECT_URL`:
   built-in store only), not per call.

## Consequences

- **Positive**: an account entered once in the registry can be used by Flow
  without a copy in the built-in store; revoking it in the registry stops
  Flow from using it.
- **Positive**: an administrator cannot point a connection at another
  person's account without that person's part in the approval.
- **Negative**: every step over a linked connection asks the registry once at
  the claim (to learn whether there are values) and once at the redemption.
  A registry outage fails these steps.
- **Negative**: an error at the claim leaves the step without a reference
  (unchanged behaviour of `SecretReferences.issue`); the provider then fails
  for lack of values instead of the step failing with `secret_unavailable`.
- **Neutral**: the realm needs a confidential client `flow-control` with a
  service account and the registry the entry `flow-control=flow` (proposal
  CORE-P03). flow-control joins no shared network (ADR 0055), so the add-on
  bundle needs a link container to the registry, as `flow-idp-link` is for
  Keycloak; this change only passes the variables through and leaves the
  link to a follow-up.

## Alternatives considered

- **Copy registry accounts into the built-in store** — rejected: two copies
  of every value, and a revocation in the registry would not reach Flow.
- **Trust the link as set by the administrator** — rejected: the registry
  cannot tell who in Flow asked, so Flow would hand any consenting person's
  account to whoever may create connections.
- **Fall back to the built-in store when the registry does not answer** —
  rejected: a linked connection has no values there, and a silent switch of
  the source is what T-23 excludes.
- **A registry call per value** — rejected: a redemption reads several names;
  each call would be a separate hand-over in the registry's journal.

## Verification

- `packages/flow-services/tests/test_registry_secrets.py` (stand-in registry
  over `httpx.MockTransport`; checked against a stand-in, not on a live
  registry).
- `packages/flow-services/tests/test_connections.py::test_registry_link_names_the_creator_and_the_data_owner_of_the_version_in_force` (DB).

## References

- papaia ADR 0021 (proposed): connection registry as a core profile.
- ADR 0051 (secret store), ADR 0052 (connections), ADR 0053 (one-time
  references), ADR 0069 (`person_id`).
- Proposal CORE-P03 (`docs/upstream/core-p03-flow-as-service-of-the-connection-registry.md`).
