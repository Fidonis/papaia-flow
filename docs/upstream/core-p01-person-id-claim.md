# CORE-P01: Stable person_id claim in the papaia realm

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 9, decisions C1 and C6; ADR 0069; SE-12 b |
| Dependencies | None. Studio, Manager and Assist build on it. |
| Patch | follows when the core maintainers agree on the design |

## Problem

- `src/infra/keycloak/realm-import/papaia-realm.json.template` declares no
  user attribute `person_id`, no user profile entry and no mapper. The suite
  clients (`librechat`, `oauth2-proxy`, `papaia-manager` and the others)
  issue tokens without a stable person identifier.
- The modules identify persons by different claims: the user id, the user
  name or the e-mail address. User name and e-mail address change. A
  suite-wide audit trail (C1), the shared inbox and the deputy record (C6)
  need one claim that every module reads the same way.
- `src/infra/keycloak/bootstrap.sh` only creates missing clients in an
  existing realm. A change to the template does not reach installed realms.

## Proposal

Decision of the client (2026-11-18, Flow ADR 0069): `person_id` is the
Keycloak user id.

1. **Client scope.** Add a default client scope `person-id` with one
   `oidc-usermodel-property-mapper` (property `id`, claim `person_id`, in
   access, ID and userinfo tokens).
2. **Assignment.** Assign the scope as default to every suite client that
   signs persons in. Never assign it to a client with a service account:
   Flow refuses a token that carries `person_id` and `client_id`.
3. **No attribute.** No user attribute `person_id` and no other mapper of
   that claim. An attribute could be edited.
4. **Existing realms.** `bootstrap.sh` applies items 1 and 2 to an existing
   realm, idempotently.
5. **Migrations.** A realm migration keeps the user ids (export and import
   with users). Otherwise every person gets a new `person_id`.

## Acceptance criteria (tests)

- A fresh import: a person token of `librechat` and of `papaia-manager`
  carries `person_id` equal to `sub`. A service account token has no
  `person_id`.
- A re-run of `bootstrap.sh` against an installed realm adds the scope
  once, and a second run changes nothing.
- `flow-doctor --realm` of papaia Flow reports no `person_id` error against
  the realm.

## Security impact

Flow and the other modules separate duties by `person_id`. The user id
cannot be changed by anyone. A second account of the same person is not
detected; the client accepted this (Flow ADR 0069, "Accepted risk").
