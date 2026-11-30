---
adr: 0158
title: Stored connections are used only while shared, from one source
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - connections
  - secrets
  - security
  - suite
supersedes: []
superseded_by: null
---

# ADR 0158: Stored connections are used only while shared, from one source

> Builds on ADR 0051 (secret store), ADR 0052 (connections and rights of
> use), ADR 0053 (one-time references) and ADR 0108 (connection registry).
> Specification FL-34, FL-17; requirements FLO-33, PLT-53.

## Context

Credentials of a connection are used by a step and never shown to a person
(FLO-33-A1). ADR 0108 let a connection take its values from the connection
registry of the core, with a hand-over sealed for one call that Flow opened
with code of its own. The registry now ships a client for its services that
opens the hand-over and keeps the values out of logs, copies and stored
state (papaia-connect, "let modules use credentials without viewing
them"); PLT-53-A2 asks that every module uses that client and carries no
code of its own for the hand-over.

Three gaps were left:

1. Rights of use (ADR 0052) only decided the author ceiling at release
   time. Withdrawing the sharing of a connection did not stop the runs that
   use it (FLO-33-A2, FL-17: "laufender Lauf hält vor dem nächsten Schritt
   mit `FLOW-CONNECTION-WITHDRAWN`").
2. A refusal of the registry (sharing ended, mandate missing, FLO-33-A4) or
   an outage of the registry (PLT-53-A3) surfaced only when the provider
   redeemed its reference, as a provider failure without the reason.
3. Flow named the person of a link to the registry for any run that used
   the connection, so a workflow of another person could use the account
   once the release was approved (PLT-53-A4).

## Decision

1. **The client of the registry.** `RegistrySecrets` calls the registry
   through `papaia_connect.client.ConnectClient`. The registry ships
   the client inside its server package, whose server dependencies Flow does
   not need; Flow vendors the client modules (`client`, `sealing`, `model`)
   unchanged as the wheel `papaia-connect-client` under
   `vendor/papaia-connect/<version>/`, built reproducibly by
   `scripts/vendor_connect_client.py` from one commit of the registry,
   with the SHA-256 of every source file and of the wheel in
   `vendor/papaia-connect/connect.lock` (checked by
   `make check-connect-client`) and in `uv.lock`. Flow keeps its own
   checks on top: the destination of the sealed claims must be a host of the
   connection with its port and must use TLS (ADR 0108 decision 4); a
   refused service token is renewed once, decided per call (a second client
   with the renewing token), so calls at the same time do not take each
   other's renewal. The vendored commit must lie on a release branch of the
   registry (`releases/*`; the script refuses any other), so it cannot be
   collected and the wheel stays reproducible from the lock.
2. **Every answer told apart.** `CONNECT-NOT-ALLOWED`,
   `-CONSENT-MISSING`, `-NOT-FOUND`, `-FORBIDDEN`, `-TARGET-NOT-APPROVED`
   and `-STATE`, and a link the person never agreed to (ADR 0108 decision
   3), are `ConnectionWithdrawnError`. `-INVALID`, `-CLOSED`, `-SEALING` and
   `-TOO-LARGE` are a refusal of the call (`SecretError`; the step fails as
   `connection`). Everything else is `SecretUnavailableError`: unreachable,
   `-KEYS`, `-JOURNAL`, `-RATE`, `-SERVICE-HELD`, `-TLS` (the registry's
   audit is not delivered), an unauthenticated token after renewal, an
   answer without a readable code, a code Flow does not know, and any
   server error (HTTP 5xx, taken from the answer, since the client tells
   only the code), whatever code it carries. None reads Flow's own store
   (T-23).
3. **Checked wherever credentials are released.** flow-control asks
   `ConnectionUse.verdict` with the identity that uses the connection (D-06):
   at the claim of a step and at the redemption of its reference (the
   identity of the run), before a poll reference is issued and at the
   redemption of a poll reference or a lease of a trigger (the identity the
   subscribing workflow runs as: its declared
   service account, `Interpreter.subscription_identity`; none when it
   declares none), and before a notification delivery gets its reference
   (the service identity of the delivery; its reference is not asked again
   at the redemption). The rule:
   - a connection linked to the registry: only for the person the link
     names (`identity_kind = person`, subject = person of the link), and
     only while the registry lists the account among those the person lets
     Flow use (`POST /api/v1/use/accounts`, which carries no value); a right
     of use in Flow does not hand a registry account to anyone else, and a
     service run, a trigger and a notification never use it. Without a
     registry configured a linked connection is `upstream_unavailable`;
   - a secret of Flow's own store: only while an active right of use of the
     connection in this environment names that person (directly or through
     a group of the directory) or that service identity. A person the
     directory marks inactive holds no right of use, neither direct nor
     through a group, as at the access check (ADR 0061); runs of a person
     whose identity is revoked stop on their own path (FL-15, D-09);
   - a connection without credentials needs no sharing (targets of the
     catalog work with the exchanged token).
4. **Outcomes at the claim.** Withdrawn: the run pauses before the step
   with cause `connection_withdrawn` (`hold_withdrawn`, like `unapproved`:
   nothing is sent and the claim does not count as an attempt). The run
   view and `GET /runs/{id}` carry the plain error `FLOW-CONNECTION-WITHDRAWN`
   ("Verbindung nicht mehr freigegeben") at the step the run waits before,
   with the next action `ask_connection_owner`; the run record carries the
   cause of its hold (`hold_cause`, the last journal cause of a paused run).
   flow-control releases such runs after 300 s (`release_withdrawn`); the
   next claim asks again and halts the run again while the sharing is still
   missing. A run held after the retries of its step (`held_reason`, ADR
   0157) is never released by this recheck, since a person continues it;
   the run view shows its own problem for it, never
   `FLOW-CONNECTION-WITHDRAWN`. A registry account named for another identity (a service run, a
   person other than the link's) cannot be shared to that identity: such a
   step fails at once with class `connection_withdrawn` and code
   `FLOW-CONNECTION-WITHDRAWN` instead of waiting, so it is not put back for
   ever. Registry not answering: the step fails with class
   `upstream_unavailable` and code `FLOW-UPSTREAM-UNAVAILABLE`; "retry from
   this step" continues once the registry answers. Another refusal of the
   registry fails the step with class `connection`.
   At a redemption the reason of the rule is the refusal
   (`secret.refused` in the governance chain, a denied row in the access
   log); the trigger provider or the step gets no values.
5. **One hand-over per use.** The check asks the registry for the usable
   accounts, not for a hand-over; the only hand-over is the redemption of
   the reference by the provider. One use of a step is one use in the
   registry's journal and in the person's "my uses" (PLT-53-A2).
6. **No second copy (FLO-33-A3).** A connection with a proposed or approved
   version linked to the registry takes no value into Flow's own store:
   `set_secret` is 409 `FLOW-CONNECTION-REGISTRY-LINKED`.

## Consequences

- **Positive**: withdrawing a right of use, or the sharing in the registry,
  stops the next step of every run that relied on it and the next poll or
  connection setup of every trigger, without a call.
- **Positive**: an account of the registry is used only for its person; a
  workflow of another person that names the connection, in a step or a
  trigger, gets nothing (PLT-53-A4).
- **Positive**: Flow has no code of its own for the sealed hand-over; a new
  client is a new run of the vendoring script.
- **Changed behaviour**: a run whose identity holds no right of use of a
  connection with stored credentials now halts before the step, also when
  its release was approved at level H beyond the author ceiling (SE-14).
  The ceiling still decides the approval path; using the credentials needs
  the sharing. A service run that names a connection linked to the registry
  halts.
- **Negative**: the client reads the clock itself (`time.time()`), so the
  expiry of a hand-over is no longer checked against an injected clock.
  Flow reads the names of the opened values from the credentials object of
  the client, which hands out values per name only; a `names()` method of
  the client would remove that access (proposal to the registry).
- **Negative**: a run waiting for a withdrawn connection is put back every
  300 s and leaves two journal entries (and, for a registry account, one
  listing of the registry, which is no use) per round while the sharing
  stays missing; there is no maximum wait, so an operator cancels a run
  that should not continue. Runs that sharing cannot help fail instead.
- **Negative**: the credentials of a step are checked twice, at the claim
  and at the redemption (one more right-of-use query, one more listing of
  the registry); the second check closes the 30 s between them.
- **Neutral**: values that Flow's own store held for a connection before it
  was linked to the registry stay there unused; deleting them is an action
  of the administrator (`DELETE` of the secret).
- **Neutral**: the correlation id of the run goes to the registry with the
  hand-over and the listing (ADR 0132), so the registry's journal row and
  Flow's `secret.delivered` row carry the same id.

## Alternatives considered

- **Depend on the registry package** — rejected: it pins another papaia-kit
  version than Flow and brings the server dependencies of the registry.
- **Keep Flow's own hand-over code** — rejected by PLT-53-A2.
- **Check the right of use of the author of the release** — rejected: the
  run acts as its person or service account (ADR 0152); sharing is with
  that identity.
- **Fail the step on a withdrawn connection** — rejected: FL-17 asks the run
  to wait before the step, so that sharing again continues it.

## Verification

- `packages/flow-services/tests/test_connection_use.py` (rule, registry
  refusals and outage against the stand-in registry, no hand-over at the
  claim, the rule at the redemption of step references, trigger leases and
  polls and before deliveries, no value in any answer, error or log; DB:
  halt before the step with `FLOW-CONNECTION-WITHDRAWN` in the run view and
  release, failure of a step
  that sharing cannot help, step failure with `upstream_unavailable`,
  rights of use by person, group and service, no right of use for a person
  the directory marks inactive).
- `packages/flow-engine/tests/test_connection_withdrawn.py` (DB: the
  recheck puts a withdrawn hold back once due, never a held or revoked run).
- `packages/flow-services/tests/test_trigger_connections.py::test_a_trigger_gets_credentials_only_while_shared_with_its_service_account` (DB).
- `packages/flow-services/tests/test_registry_secrets.py` (client of the
  registry, every answer told apart, renewal per call, usable accounts).
- `packages/flow-services/tests/test_run_view.py` and
  `apps/console/test/RunPage.test.tsx` (the plain text in the run view; a
  held run shows its own problem).
- `packages/flow-services/tests/test_connections.py::test_flow_keeps_no_second_copy_of_a_registry_account` (DB).
- `scripts/tests/test_vendor_connect_client.py`.
- Checked against a stand-in registry, not on a live registry; the joint
  tests on the reference stack prove FLO-33 and PLT-53 end to end.
