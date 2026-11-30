---
adr: 0057
title: IdP setup as an admin tool and one key per service identity
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - operations
supersedes: null
superseded_by: null
---

# ADR 0057: IdP setup as an admin tool and one key per service identity

## Context

ADR 0056 left two gaps. The realm was configured by a dev script, so an
installation had no supported way to reach the state that `flow-doctor
--realm` checks. And every service identity authenticated at the IdP with
the client key of `flow-control`: one leaked or rotated key affected all of
them, and the IdP could not tell the identities apart by credential.

## Decision

- **`flow-idp setup`** brings a realm into the state Flow needs. The
  installation describes it in a TOML file (realm, Flow client, OIDC
  resources, service identities with the path of their public JWKS). The
  tool reads the realm over the admin API, computes the changes and applies
  them; it is idempotent (a second run changes nothing). `--dry-run` prints
  the changes and exits 3 when some are pending; keys appear by `kid` and
  thumbprint, never as key material. After applying, the tool runs the
  checks of `flow-doctor --realm` and exits 1 on an error the tool cannot
  fix itself (e.g. the legacy token exchange is a server setting).
- **Scope of the tool**: it touches only what it manages: client `flow`
  (`private_key_jwt`, no `fullScopeAllowed`, standard token exchange), one
  bearer-only client and one audience scope per resource, one client per
  service identity, the marker role `flow-service-identity`, and the client
  profile and policy `flow-downscope`. Other attributes, clients, profiles
  and policies stay as they are. It never deletes.
- **One credential per identity**: every service identity has its own ES256
  key for `private_key_jwt` (`flow-pki idp-identity ID --out DIR`; the `kid`
  carries the RFC 7638 thumbprint). Keycloak 26.7 accepts `private_key_jwt`
  for the client credentials grant, so no client secret is used at all.
  `flow-control` loads the keys from `FLOW_IDP_IDENTITY_KEYS` and refuses to
  start when two identities, or an identity and the Flow client, share a
  key. A service identity without its own key gets no token (no fallback to
  the Flow key; the step fails with `token`, fail closed).
- **Doctor**: `flow-doctor --realm` reports a service identity that does not
  use `private_key_jwt` or has no registered key, and any two Flow clients
  that share a credential (same public key under any `kid`, or the same key
  URL). The tool refuses such a configuration before it changes anything.
- **Dev**: `make dev-idp` (part of `make dev-flow-up`) runs the same tool
  with `deploy/compose/dev/keycloak/idp-setup.toml`; the dev script is gone.

## Consequences

- **Positive**: one supported path from an empty realm to a checked one;
  identities rotate independently (P-08) and the IdP can revoke one without
  touching the others; the dry run makes every change reviewable.
- **Negative**: one more key file per identity in `flow-control`; adding a
  service identity means a key, a line in the TOML file and a run of the
  tool. The tool does not remove identities or resources that were dropped
  from the file; the operator removes them in the IdP.
