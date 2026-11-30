---
adr: 0139
title: The delegation is granted on one page at the holder
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - ui
supersedes: null
superseded_by: null
---

# ADR 0139: The delegation is granted on one page at the holder

> Closes the open point "grant page and callback" of ADR 0137.

## Context

Delegations were granted in several places, each with its own password
prompt. The specification wants one grant page at the holder of the
delegation (target `flow:delegation`), the password entered exactly once at
the IdP, a return to the page the person came from with the inputs kept,
and card and receipt texts whose dates come from the lifetime in force,
never from numbers in the code (FL-15, FL-22, sicherheit 1.10,
oberflaeche 2.5; RE-69, RE-80, E-22, Ä-57).

## Decision

1. **The page.** flow-control, the holder of the delegation key (ADR 0137
   decision 7), serves `GET/POST /delegation` and
   `GET /auth/delegation/callback` on its own TLS listener
   `FLOW_DELEGATION_PORT`, only when the key is mounted. The ingress routes
   only these two paths there. The target is
   `{FLOW_PUBLIC_URL}/delegation?return_to={from}`, optionally with
   `pk_idem`.
2. **The card.** Title "Vollmacht für Ihre Abläufe", the sentence "Sie gilt,
   solange Sie Abläufe mindestens alle <Leerlauf> Tage nutzen, höchstens bis
   <Wochentag, Datum>." with `<Leerlauf>` = `delegations.idle_days` and
   `<Datum>` = today + `delegations.max_days` of the limits in force
   (`Limits`), in the time zone of the installation (`FLOW_TIMEZONE`); never
   "einmalig". German, or English when the browser prefers it. The page asks
   for no password.
3. **The sign-in.** "Vollmacht erteilen" starts the code flow with PKCE
   `S256` at `flow-engine`: `scope=openid offline_access`, `prompt=login`,
   `max_age=300`, a fresh `state` and `nonce`. This is the one password prompt
   of the grant; federated persons sign in at their upstream provider. The
   authorization endpoint is `FLOW_DELEGATION_AUTHORIZE_URL`, by default the
   one of the platform's Keycloak under `FLOW_OIDC_ISSUER`.
4. **The pending grant** (state, nonce, verifier, return target, `pk_idem`,
   language, ten minutes) is sealed with AES-256-GCM into the cookie
   `__Host-flow-delegation` (`HttpOnly`, `Secure`, `SameSite=Lax`, path `/`).
   Its key is derived from the delegation key with HKDF, so no second key is
   mounted and a restore with a new key ends every pending grant. The cookie
   is cleared with every answer of the callback. An answer without the
   cookie of the browser that started, with another state or after ten
   minutes grants nothing.
5. **The callback** redeems the code at the token endpoint with
   `private_key_jwt` and the verifier (`KeycloakExchange.redeem_code`). The
   ID token must be signed by the issuer for `flow-engine` (`aud`, `azp`),
   unexpired, of type `ID`, with the nonce of the grant and a numeric
   `auth_time`; the answer must grant `offline_access`. The grant itself is
   `RunDelegations.grant` (sign-in at most 300 s old, sealed material,
   governance entry and `papaia.audit/1` row `delegation_granted` with the
   correlation id of the request). No token is logged or shown.
6. **The return.** `return_to` is a `from` value
   (`<module>:<target>:<key>`) and becomes an address only through the
   platform catalog: `public_url` of a running module joined with the pattern
   of the named target. Anything else is discarded without a message: no
   redirect, and the receipt stays on the page of Flow. After a grant the
   answer is `303` to the origin with `delegation=granted`,
   `delegation_until=<date>` (the receipt date, the end of the delegation
   `max_expires_at`) and `pk_idem`, so the origin shows "Vollmacht erteilt bis
   <Datum>." and runs its deferred action exactly once. "Abbrechen", and a
   sign-in broken off at the IdP, return the same way without these
   parameters.
7. **The boundary.** Every query and form field is known, single and of its
   shape (`pk_idem` `[A-Za-z0-9-]{1,64}`, state 43 characters, a form body
   of at most 4 KiB); an unknown or repeated field is refused with 400. A
   grant from another origin (`Origin`, `Sec-Fetch-Site: cross-site`) is
   refused with 403. Every answer carries `Cache-Control: no-store`, a
   `Content-Security-Policy` without any source and with
   `frame-ancestors 'none'`, `X-Frame-Options: DENY` and
   `Referrer-Policy: no-referrer`.

## Consequences

- Me "In meinem Namen", Studio, Assistant and the pages of Flow link to one
  page; none of them runs a sign-in of its own for the grant.
- Changing `FLOW_DELEGATION_IDLE_DAYS` / `FLOW_DELEGATION_MAX_DAYS` changes
  card and receipt without a code change.
- The return rule is the `resolve_from` rule of the platform contract; Flow
  applies it in `return_path.py` until the pinned release of the contract
  package ships the function.

## Open

- The platform catalog does not yet publish `delegations.idle_days` /
  `delegations.max_days`; the values reach Flow as the settings of ADR 0137.
- The compose service, port and ingress route of the listener, together with
  the volume `flow-delegation-key`, follow with the deployment ticket
  (ADR 0137 Open); the catalog entry `ui[].targets.delegation` comes with the
  user interface entry of Flow.
- The links from Me stay with the personal area. The endpoints it calls,
  `GET /me/delegations` and `DELETE /me/delegations/{id}` (also
  `…/{id}/flow.run`), are served beside the settings base (ADR 0137 Open).

## Addendum (FLOW-107): the origin of the grant form

Decision 7 served the page with `Referrer-Policy: no-referrer`. With that
policy a browser sends the POST of the page's own form with `Origin: null`
(Fetch, "serializing a request origin"), and the origin check refused it:
no person could grant the delegation in a browser. The smoke test set
`Origin` by hand and did not see it.

1. **The policy.** Every answer of the page (card, refusals, receipt,
   redirects) carries `Referrer-Policy: same-origin`. The browser then sends
   the real origin with the same-origin form POST. `same-origin` and not
   `strict-origin`: the page's address (`return_to`, `pk_idem`) stays within
   the installation, and neither the identity provider nor the return target
   receives a `Referer`, not even the origin. The page still has no CSP
   `form-action` or `sandbox` and no `Cross-Origin-*` header, and nothing
   redirects between the card and its POST, so nothing else makes the browser
   fall back to an opaque origin.
2. **The check stays strict.** `POST /delegation` (grant and cancel) is
   accepted only when there is exactly one `Origin` header and it equals the
   origin of `FLOW_PUBLIC_URL` (scheme, host and port), and `Sec-Fetch-Site`,
   when sent, is `same-origin`. `Origin: null`, any other origin and a
   missing `Origin` are refused with 403 and the German text "Diese Anfrage
   kommt nicht von der Erteilungsseite.". The expected origin comes only from
   the configuration, never from `Host`, `X-Forwarded-*` or `Forwarded`.
3. **No fallback.** Current browsers send `Origin` with every form POST, and
   with decision 1 it is the real one, so no fallback is needed. In
   particular `Sec-Fetch-Site: same-origin` without `Origin` is refused. A
   fallback would only be allowed together with a token of the page and
   needs a new addendum.
4. **The log.** A refusal is logged with its reason code (`foreign`), its
   status and the `Origin` value only: printable characters, at most 128.
   It never logs a cookie, a token or the form body.
5. **The smoke test.** The grant step reads the page and posts its form as a
   browser does: `Origin` comes from the page's `Referrer-Policy` (`null`
   under `no-referrer`) and is never set by hand. If the page is served with
   `no-referrer`, the step fails with
   "Vollmacht / delegation 403 (no-referrer)".
