---
adr: 0169
title: Person webhooks, declared service accounts and locked accounts
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - identity
  - api
  - security
supersedes: []
superseded_by: null
---

# ADR 0169: Person webhooks, declared service accounts and locked accounts

> FLO-28-A4, FLO-28-A5, FLO-27 (editor field and CLI) and PLT-15 for Flow.
> Builds on ADR 0133 (the identity record of a run), ADR 0137 (delegations
> held by flow-control) and ADR 0152 (rights of use per service account).

## Context

Every run acts as exactly one named identity (FL-14, D-06). Three parts
were still open:

- a webhook called by a person with their own token (FLO-28-A4 a) had no
  route; webhooks of providers (`webhook/receive@1`) are signed system
  calls that run as a service account;
- a service account existed for Flow as soon as somebody held a right of
  use on it, while in the platform an account exists only because a
  manifest declares it under `exposes[].service_accounts` (PLT-15);
- a locked or deleted service account made a step fail like any refused
  token request, so its run could be retried, and nobody responsible for
  the account learned of it (FLO-28-A5).

The editor and the command line had no way to name the identity.

## Decision

1. **Person webhook.** The built-in trigger `webhook@1` is answered by
   flow-api at `POST /api/v1/webhooks/{name}`. Issuer, audience and expiry of
   the bearer token are checked like on every call; without a valid token
   the answer is 401 and no run starts. Only a person's token starts a run
   (a service account's token is 403 `FLOW-WEBHOOK-PERSON-ONLY`: no fallback
   from a person to an account). The body has only `input`; unknown fields
   are refused. The caller needs `START_WORKFLOW` on the workflow; a
   workflow without the trigger answers 404 like one that does not exist.
   The run carries trigger `webhook`, kind `person` and the person as
   subject. The validator refuses `webhook@1` in a workflow that runs as a
   service account (`FLOW-IDENTITY-WEBHOOK-PERSON`).
2. **No custody of the token.** A webhook start needs the person's
   delegation `flow.run` (ADR 0137). flow-control refuses the start with
   `FLOW-DELEGATION-REQUIRED` when it holds no delegations, so the token is
   checked and never sealed or stored.
3. **Declared accounts.** Whenever `FLOW_MANIFEST` names Flow's manifest,
   flow-api and flow-control read it; with `PAPAIA_MODE=suite` the process
   does not start without it. The add-on always sets `FLOW_MANIFEST` (the
   file is part of the add-on, mounted read-only), so the add-on enforces
   declared accounts whatever its `PAPAIA_MODE`. Only accounts of `exposes[].service_accounts` are offered,
   saved in a draft, submitted, activated or handed a token; any other is
   403 `FLOW-SERVICE-ACCOUNT-UNDECLARED`. `svc-flow-notify` belongs to Flow's
   notifications and is never offered. The standalone edition has no
   manifest; there the identity provider's own set-up declares the accounts.
4. **Locked accounts.** When the identity provider refuses the account's own
   grant (`invalid_client`, `unauthorized_client`, `invalid_grant`), the step
   gets no token and the run halts before its call with `identity_revoked`,
   like the run of a revoked person: nothing releases it and it never acts
   as another identity. The persons who may assign the account in the
   environment and the submitter of the release are told once per run
   (notice kind `account_locked`, built-in text without run values). Locked
   or deleted persons keep the existing path (directory lock, revocation).
   The token endpoint answers `invalid_client` also when the client
   assertion of the account fails (a rotated or wrong key, a wrong JWKS),
   and its `error_description` is not a contract to tell the cases apart.
   Flow does not try: such a misconfiguration halts the account's runs for
   good as well (fail closed) and the notice names a locked account.
5. **Editor and command line.** The editor shows "Weitere Einstellungen ›
   Identität" with the starting person and the accounts of
   `GET /service-accounts`; an account the person may not use stays visible
   but cannot be chosen. `flow workflow apply` and `flow release submit` take
   `--identity caller|svc-flow-<purpose>`, and `flow workflow
   service-accounts` lists the choosable accounts. flow-api checks the
   choice in every case.

## Consequences

- In the add-on a service workflow needs its account declared in Flow's
  manifest. This change declares no new account (least privilege); an
  operator adds the accounts an installation needs to the manifest.
  Superseded in part by ADR 0209: an update of the bundle replaces the
  manifest, so the add-on itself declares `svc-flow-events` for runs no
  person starts.
- A key misconfiguration of a service account (rotation without the new
  key in the identity provider, a wrong JWKS) halts its running runs with
  `identity_revoked`; they cannot be released and must be started again
  once the key is fixed (operations: `docs/operations/idp-setup.md`).
- No new client, scope, role, network or volume; the manifest is an existing
  file of the add-on, bound read-only.
- Migrations: flow_exec 0022 lets the revocation mark service runs (the
  restore mark stays a matter of person runs); flow_api 0041 adds the notice
  kind `account_locked`.

## Open

- Joint tests on a running stack with a locked account in the identity
  provider.
