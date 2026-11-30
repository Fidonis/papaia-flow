---
adr: 0147
title: The console signs persons in through flow-api as backend for frontend
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - console
  - identity
  - security
supersedes: []
superseded_by: null
---

# ADR 0147: The console signs persons in through flow-api as backend for frontend

> First part of the console (`apps/console`, FL-01, FL-12). Builds on the
> client `flow-console` of ADR 0129. Pages, the shell of the platform and the
> delivery of the console in the image and the add-on come later.
>
> Amended by ADR 0178 on 2026-11-24: sessions, pending sign-ins and
> decisions no longer live in the memory of flow-api but sealed in
> `flow_api.console_state`, shared by every replica.

## Context

Flow had no user interface. Persons sign in through the shared realm, and the
console must hold no token in the browser (FLO-01-A4, PLT-29-A2). The client
`flow-console` is confidential with `private_key_jwt`, code flow with PKCE
`S256` only, no password grant, never an audience; the audience of the API
(`aud-flow`) is an optional scope asked for at the sign-in (RE-97). Signing out
in one module must end the session in every module (PLT-29-A1).

## Decision

1. **flow-api is the backend for frontend.** With `FLOW_CONSOLE_CLIENT_KEY`
   set, flow-api puts the console in front of the API
   (`papaia_flow_services.console`). The console talks only to flow-api under
   the same origin. Without the setting nothing changes.
2. **Sign-in.** `GET /auth/login` starts the code flow of `flow-console`:
   `state`, `nonce` and a PKCE verifier per sign-in (challenge `S256`), scope
   `openid aud-flow` (the default scopes come from the realm), the return
   address only a path of the console. The pending sign-in is bound to the
   browser by the cookie `__Host-flow_login` (10 minutes). `GET /auth/callback`
   redeems the code with the verifier and a client assertion (`private_key_jwt`,
   ES256), checks the access token as the API does (issuer, audience `flow`,
   `azp` `flow-console`, a person) and the ID token (signature, issuer,
   audience and `azp` `flow-console`, `nonce`, expiry, same subject).
3. **The session lives in flow-api.** The browser gets
   `__Host-flow_session` (`Secure`, `HttpOnly`, `SameSite=Lax`, path `/`, no
   domain). The store keeps the SHA-256 of the cookie value, the tokens and a
   synchronizer token; it is bounded (10,000 sessions). A session ends with
   the idle time of the identity provider (`refresh_expires_in`); every
   renewal of the access token moves the end by the idle time named in the
   renewal, never past 12 hours after the sign-in. `GET /auth/session` names the
   person (`name`, the display name, and `user`, the account name of
   `preferred_username`) and the `flow-*` roles and hands out the synchronizer
   token; no token value ever leaves flow-api. The smoke test tells its check
   accounts by `user`: an account of the platform realm has a display name of
   its own (FLOW-102).
4. **API with the session.** A call to `/api/` or `/mcp/` with the session
   cookie and without an `Authorization` header reaches the API with the
   person's access token; the cookie is removed. Writing calls need
   `X-Flow-CSRF` with the synchronizer token and the console's origin
   (`Origin`, else `Sec-Fetch-Site: same-origin`); otherwise 403. A token
   that is about to expire is renewed with the refresh token (client
   assertion); a refused renewal ends the session (401). A call with its own
   bearer token passes unchanged, so other modules and the CLI are not
   affected. The API checks the rights on every request as before; a person
   without a `flow-*` role gets 403 there.
5. **Pages.** Every other path is a page: without a session it leads to
   `/auth/login` with the path as return address; with a session flow-api
   answers `index.html` of `FLOW_CONSOLE_DIR` (403 for a person without a
   `flow-*` role, whom the console shows "Kein Zugang" with
   `FLOW_CONSOLE_CONTACT` and the correlation id). Console answers carry the
   content policy `default-src 'self'; script-src 'self'; style-src 'self';
   img-src 'self' data:; connect-src 'self'; frame-ancestors 'none';
   base-uri 'none'; form-action 'self'`; the bundle has no inline script, so
   no nonce is needed.
6. **Sign-out.** `POST /auth/logout` (synchronizer token and origin) deletes
   the session and ends the session at the identity provider from the
   server: a `POST` to the end-session endpoint with the refresh token and
   the client assertion (`private_key_jwt`); the answer sends the browser to
   `/`. Only if the identity provider refuses that, the answer names the
   end-session endpoint with `client_id` and `post_logout_redirect_uri` and
   never with `id_token_hint` or another token, so no token reaches the
   browser, its history or an access log (PLT-29-A2); the identity provider
   may then ask the person to confirm. flow-api keeps no ID token. `POST /auth/backchannel-logout` takes the logout token of
   OpenID Connect Back-Channel Logout 1.0: signature, issuer, audience,
   `iat` within 5 minutes, the logout event, no `nonce`, `sid` or `sub`, a
   `jti` seen only once; it ends every console session of that `sid` (else
   of that `sub`).
7. **Settings.** `FLOW_CONSOLE_URL` is an origin (`https`; `http` only on
   loopback). Missing authorization, token, JWKS and logout endpoints come
   from the discovery document (ADR 0109); without `end_session_endpoint`
   signing out ends the console session only. The client key is the P-256
   key `flow-pki idp-identity` writes for `flow-console`, its `kid` from the
   JWKS file next to it. A setting that does not fit stops the start of
   flow-api; the endpoints are checked after discovery filled them, so the
   issuer alone is enough.
8. **Console app.** `apps/console` is React 19 with Vite and TypeScript, the
   texts in `src/i18n/{de,en}.json` (the "Kein Zugang" wording of the kit's
   state texts), the kit's TypeScript package from
   `vendor/papaia-kit/js/` (integrity in `package-lock.json`). It mounts
   into `main#pk-main`. Unit tests with Vitest (lines at least 70 %) and
   browser tests with Playwright against a test issuer run in CI
   (`make console-test`, `make console-e2e`).

9. **Decisions with the decision scope (FLO-09, FLO-10-A4; SE-48 b).** The
   session asks for `openid aud-flow` and never for `flow:approval.decide`.
   A decision of an approval or form step goes to `POST /auth/decision`
   (session, synchronizer token, origin, `Idempotency-Key`; a closed body of
   `task`, `outcome`, `parameter_hash`, `form`). flow-api keeps it server-side
   for five minutes, bound to the digest of the session cookie and the
   person, and sends the browser to the identity provider with
   `openid aud-flow flow:approval.decide` (PKCE, nonce, the one redirect
   address of the client). The callback redeems the code, requires the same
   person and the scope, sends the one decision in process to the API with
   that token and drops the tokens; the page reads the answer once by a
   random id. The API refuses a token with the scope on every operation but
   the three decisions (`FLOW-APPROVAL-SCOPE-DECISION-ONLY`), so the token
   decides and does nothing else. `flow-console` is the only decision client
   (`decision_clients` of the manifest and of both realm setups); no `azp`
   exception is added, and the relay's for Studio is unchanged.

10. **The server-side list of deciding clients (FLO-30-A6, FL-16).** flow-api
    does not rely on the identity provider alone: on each of the three
    decisions it requires the token's `azp` to be a decision client
    (`FLOW_DECISION_CLIENTS`, set from `decision_clients` of the bundle,
    default `flow-console`) or a module client that the relay contract names
    for that route. Any other client is refused with
    `FLOW-APPROVAL-CLIENT-REFUSED` before a store is asked, so a client that
    holds the scope by a mistake of the realm still never decides. The MCP
    surfaces refuse a token with the scope outright; they have no decision
    tool (T-19, KE-28).

## Consequences

- No token is in `localStorage`, `sessionStorage`, IndexedDB, a readable
  cookie, an answer to the browser or an address the browser opens, also not
  when signing out.
- `GET /auth/login` needs no session and adds a pending sign-in each time;
  the oldest of 10,000 give way. The reverse proxy limits the rate of
  `/auth/` per client address (`docs/operations/console.md`), so a flood
  cannot push out the sign-ins of persons.
- Sessions are held in the memory of one flow-api process. A restart, or a
  second replica, asks for the sign-in again; the session of the identity
  provider answers it without a password. A back-channel logout reaches only
  the process the identity provider calls.
- Signing in and out writes no row of `papaia.audit/1`: flow-api has no
  writing database role (ADR 0044), and the session is no record of Flow; the
  identity provider records sign-ins and sign-outs. Log lines name counts
  only, never a person or a token.

## Open points

- Delivery: done. The Flow image builds the console and sets
  `FLOW_CONSOLE_DIR`; flow-pki-init makes the key of `flow-console` in
  flow-api's directory; the add-on declares its public key in `client_keys`,
  the standalone setup registers it with the addresses of the installation;
  the edge of the edition and the way in of flow-api pass `/`, `/auth/`
  (rate-limited per client address) and `/assets/`
  (`docs/operations/console.md`, "Deliveries").
- In the stack the redirect and logout addresses of `flow-console` belong to
  the core's realm sync, which does not set them yet, and its key is
  registered by the first sync after flow-pki-init wrote it
  (`deploy/papaia-addon/README.md`, "Console").
- The shell of the platform (`render_shell()`, `pkShell.update()`), the
  generated API client and the pages (FLOW-009 and later).
- Flow's own realm setup gives `flow-console` the default scope `person-id`;
  the platform realm names it `papaia-person`. The console asks for neither,
  so both work.
- Sessions shared between replicas of flow-api.
- In the stack the scope `flow:approval.decide` and its assignment to
  `flow-console` belong to the core's realm sync, which does not read
  `decision_clients` of the manifest yet. Until it does, the identity
  provider of the stack refuses the scope and the console page says
  `FLOW-APPROVAL-SCOPE-REQUIRED` (it fails closed); Flow's own realm setups
  set it.
