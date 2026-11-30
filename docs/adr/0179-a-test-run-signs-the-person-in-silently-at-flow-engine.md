---
adr: 0179
title: A test run signs the person in silently at flow-engine
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - security
  - console
  - identity
supersedes: []
superseded_by: null
---

# ADR 0179: A test run signs the person in silently at flow-engine

> A test run of the console needs no delegation. flow-api sends the browser
> once to the identity provider for `flow-engine` with `prompt=none`, scope
> `openid` and PKCE; flow-control redeems the code with the key of
> `flow-engine` and holds the access token in memory for the test run only.
> A step of the test run exchanges it per step like a run does. The sign-in
> addresses of both clients come from the manifest key `client_addresses`.

## Context

A test run walks a workflow without writing (FL-05, ADR 0163). Reading steps
need data of the person (EF-01, modul-flow 3.3), so they need a token of the
person for the audience of their resource. The console's client
`flow-console` holds the person's session token for the audience `flow`
only; it must never be exchanged for another module (FL-15). A run gets the
person's token from a delegation (ADR 0137), but asking for a delegation
before a test run would make every author grant offline access first, and
FL-15 allows the exception of a test run under the live sign-in.

The redirect addresses of `flow-console` and `flow-engine` were entered by
hand in the core's realm (bundle README). CORE-081 adds the manifest key
`client_addresses` (contract generation 18), set by the core's realm sync.

## Decision

1. **Silent sign-in.** `POST /auth/test-run` (same origin, CSRF header,
   a Flow role, `Idempotency-Key`) checks the request as the test-run route
   does and keeps it in flow-api's memory, one per session, at most 300 s.
   It answers the address of the authorization endpoint with
   `client_id=flow-engine`, `prompt=none`, scope exactly `openid`, PKCE
   `S256`, `state` and `nonce`. The callback `/auth/test-run/callback` is
   served by flow-api; it takes known fields only and checks state, the
   session cookie and the person that started.
2. **Redemption in flow-control.** flow-api hands code, verifier, nonce,
   callback, `sub`, workflow and actor to flow-control
   (`redeem_trial_code`, an unstored command). flow-control redeems with
   `private_key_jwt` of `flow-engine`. It accepts only an ID token for
   `flow-engine` signed by the issuer with the nonce and the session's
   `sub`, and an access token of the issuer for `flow-engine` with the same
   `sub`, at most one audience, at most 305 s of life and without
   `offline_access`. A refresh token is discarded; an offline one is revoked
   (RFC 7009) and the sign-in refused. The console's client never holds a
   token of `flow-engine`.
3. **Custody.** `TrialCustody` keeps the access token in flow-control memory
   under a random trial id, bound to `sub`, bounded to 1000 test runs and
   to the token's expiry (240 s, test profile 60 s). `end_trial` drops it
   after the test run, in every outcome. It is never written to the
   database, a log, the audit row or a cookie.
4. **Per-step exchange.** `StepAuth.for_trial(trial, provider, trust,
   identity, …)` applies the checks of `for_step`: no token for an external
   provider or another person (SE-93), service accounts only as declared
   (ADR 0169); the person's step exchanges the held token for exactly the
   step's audience. It reads no run record, no vault and no delegation. An
   ended or expired test run answers `reauth`.
5. **No fallback.** `login_required` or `interaction_required` is
   `FLOW-TRIAL-SIGN-IN-REQUIRED` (401): the page asks the person to sign in
   again and nothing starts. Any other answer is
   `FLOW-TRIAL-SIGN-IN-FAILED` (502) with the error class only. No test run
   falls back to a delegation or a service account.
6. **Audit.** The redemption writes one `papaia.audit/1` row
   `workflow.test_run_sign_in` (object: the workflow, actor: the person,
   `mode: test`, the correlation id of the start; `denied` with
   `FLOW-TRIAL-SIGN-IN-FAILED` when refused), never with a code, verifier or
   token.
7. **Sign-in addresses from the manifest.** `requires.addon_api` is `[18]`.
   `client_addresses` declares for the host of `integration.nginx`:
   `flow-console` with `/auth/callback`, its web origin, `/` after logout
   and `/auth/backchannel-logout`; `flow-engine` with
   `/auth/delegation/callback` and `/auth/test-run/callback`. The bundle
   README drops the step by hand. Standalone, `flow-idp setup
   --console-url` sets both callbacks of `flow-engine`.

## Rejected

- **Exchanging the console's session token.** It would turn the console's
  client into a holder of tokens for other modules (FL-15).
- **A delegation for every test run.** It asks for an offline grant the
  test run does not need.
- **Holding the token in flow-api.** flow-api is the way in from the
  browser; the key of `flow-engine` and every token of other audiences stay
  in flow-control.
- **A redirect address in an environment setting of the realm.** The
  manifest names exact paths; nothing is entered by hand.

## Consequences

- A test run of an add-on installation needs core 1.10.0 with generation 18.
- The test-run route of the API does not use the held token yet; the walk of
  reading steps with `for_trial` is the next step (FLOW-084).
- flow-api keeps a pending test run per session in memory; a restart of
  flow-api loses it and the person starts again.

## Open

- The worker call of a reading step with the held token (FLOW-084).
- A live realm test of the silent sign-in and the realm sync of
  `client_addresses`.
