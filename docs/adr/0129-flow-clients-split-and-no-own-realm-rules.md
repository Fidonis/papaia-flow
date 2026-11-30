---
adr: 0129
title: Flow's clients are split and Flow keeps no realm rules of its own
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - suite
supersedes:
  - 0056
  - 0127
superseded_by: null
---

# ADR 0129: Flow's clients are split and Flow keeps no realm rules of its own

> Supersedes in part ADR 0056 (the downscoping policy `flow-downscope` and
> `flow` as the exchanging client) and ADR 0127, point 3 (`exchange_clients`).

## Context

Until now one client `flow` was both the audience of the Flow API and the
client that exchanged tokens for the steps of a run (ADR 0056). Every token
another module exchanged for the audience `flow` named `flow` in `aud`, so
Flow could exchange it again for any target it was allowed: a token meant
for Flow's API became a key to everything Flow reaches. The setup also
created a client policy `flow-downscope` whose only condition was the grant
type token exchange. It applied to every client of the realm, including
other modules, and its executor `downscope-assertion-grant-enforcer` refuses
the exchange with `scope=aud-<audience>` that the platform's naming register
prescribes. Further settings (`exchange_clients`, the removal of the
decision scope from every client) changed clients that are not Flow's.

## Decision

1. **Four clients** with the names of the platform's naming register
   (`papaia_flow_services.names`):
   - `flow`: bearer-only resource server, the only audience of Flow, no
     token exchange, no credential;
   - `flow-engine`: confidential with `private_key_jwt`, token exchange,
     optional `offline_access`; the key of flow-control's IdP client
     (`FLOW_IDP_CLIENT_KEY`) belongs to it, and `FLOW_IDP_CLIENT_ID`
     defaults to it;
   - `flow-console`: confidential with `private_key_jwt`, code flow with
     PKCE S256, token exchange of its own tokens only, `aud-flow` as an
     optional scope (created when `console_client_jwks` is set);
   - `flow-cli`: public, device flow, no token exchange, `aud-flow` as an
     optional scope (created with `cli = true`).
2. **Separation rule.** No client of Flow that exchanges or signs in is an
   audience: `names.check_audience` refuses them as target or resource, and
   `flow-doctor --realm` reports
   any scope or mapper that adds one of them to `aud`. Flow exchanges only a
   subject token whose `azp` is the exchanging client itself; a token issued
   to another client is refused before the IdP is asked (the IdP refuses it
   as well). The wiring refuses to start when `FLOW_IDP_CLIENT_ID` is the
   audience of the API.
3. **One scope name for Flow's audience.** The scope of the audience `flow`
   is `aud-flow` (naming register); the unprefixed scope `flow` an earlier
   setup created is removed. Scope names are written out, never built:
   building `aud-<audience>` belongs to the kit's `exchange_scope`, which
   the services do not depend on yet. Resource scopes keep their names until
   the steps exchange through the kit; a client of Flow is never a target
   or a resource.
4. **No realm rules of Flow.** The setup creates no client policy and no
   client profile; the retired `flow-downscope` policy and profile are
   removed, other policies stay. `flow-doctor --realm` reports an enabled
   policy without a condition that limits it to named clients or scopes
   (`client-roles`, `client-scopes`, `client-attributes`; `grant-type`,
   `any-client` and `client-access-type` limit nothing) and any profile
   that uses the downscoping executor. What a step may receive is bounded by the scopes
   assigned to `flow-engine` and by the policies of the platform.
5. **No foreign client is changed.** `default_scope_clients`,
   `decision_clients`, the `client_id` of every `[[identities]]` entry and
   of `[directory]` accept Flow's clients only (names of the forms the
   naming register reserves for Flow: `flow`, `flow-*`, `svc-flow-*`,
   `papaia-flow-*`; the four client names are refused as service
   identities); `exchange_clients` and `flow_client` are refused with the
   reason, unknown keys in every table too. Reported (exit 1), not
   changed: a client of Flow's name form that another module owns
   (`papaia.owner` other than `flow`), together with its scopes, roles and
   key; a foreign client holding `flow:approval.decide`; a foreign client
   holding the retired scope `flow` (the scope is not deleted while one
   does, since deleting a scope removes it from every client); a resource
   client without `papaia.owner=flow` that differs from a bearer-only
   resource; an existing resource scope without the audience mapper and
   without `papaia.owner=flow` (an audience mapper there would reach every
   client holding the scope), which is then assigned to no client of Flow.
   Audience scopes the setup creates carry `papaia.owner=flow`. An upgrade
   removes the key (`jwks.string`, `jwks.url`) an earlier setup gave `flow`
   (sent as empty values, since the admin API keeps an attribute left out of
   an update);
   a client secret Keycloak keeps for it is unusable because `flow` is
   bearer-only, and `flow-doctor --realm` reports a key on `flow`. A client of Flow holding the decision scope
   without being named for it loses it (SE-48 b). Resource clients the
   setup creates carry `papaia.owner=flow`. Other modules reach Flow through
   the platform's pairings, which assign `aud-flow`. flow-control accepts
   only `flow-engine` as the exchanging client of the steps; `flow`,
   `flow-console` and `flow-cli` are refused at start.
6. **Standalone only.** In a realm the platform's realm sync manages (a Flow
   client carries `papaia.managed=true`), the sync owns Flow's clients; the
   setup refuses to run and changes nothing (exit 2).

## Consequences

- Steps that act as the person exchange only tokens of `flow-engine`
  itself. Until the delegation of a person to `flow-engine` exists, a step
  whose subject token was issued to another client is refused (`token`) and
  sends nothing (fail closed). Service identities are not affected.
- Existing realms are converted by running the setup once: `flow` becomes
  bearer-only, `flow-engine` is created with the existing key, the retired
  policy, profile and scope are removed. The setting `flow_client_jwks` is
  renamed `engine_client_jwks`.
- In the stack, the key of `flow-engine` and of `flow-console` has to reach
  the realm without an administration token of the host; that path belongs
  to the platform and is not part of this decision.
- On the upgrade of a realm in which `exchange_clients` gave other modules
  the scope `flow`, those clients keep it and the setup names them until
  they hold `aud-flow`; Flow's setup gives them no replacement.

## Open points

- The resource scopes are not yet `aud-<audience>` (scope rule of the
  kit); the conversion follows with the steps that exchange through the
  kit.
- A path of the platform that registers the keys of `flow-engine` and
  `flow-console` without an administration token on the host does not exist
  yet; until then `flow-engine` fails closed in a realm the sync manages.
- The setup writes no `papaia.audit/1` row of its own; the changes it
  applies, including the deletes of the retired objects, are recorded only
  by the IdP's admin events.
- Steps in caller mode stay refused until the delegation of a person to
  `flow-engine` exists.

## Tests

- `packages/flow-services/tests/test_idp_setup.py` (client shapes, no
  policy, retired objects, no foreign client changed, managed realm refused,
  idempotent).
- `packages/flow-services/tests/test_realm_doctor.py` (bearer-only `flow`,
  `flow-engine`, separation rule, policies).
- `packages/flow-services/tests/test_exchange.py` (a token exchanged for
  `flow` is not exchanged again, no client of Flow as target).
- `packages/flow-services/tests/test_flow_names.py` (names, wiring).
- `make check-names` (names against the register of the kit).
