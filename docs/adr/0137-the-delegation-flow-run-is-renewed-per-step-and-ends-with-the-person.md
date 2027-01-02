---
adr: 0137
title: The delegation flow.run is renewed per step and ends with the person
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - runs
supersedes: null
superseded_by: null
---

# ADR 0137: The delegation flow.run is renewed per step and ends with the person

> Amends ADR 0055 where a delegation key is configured: a person run keeps no
> start token and has no section; each step redeems the delegation instead.

## Context

A run of identity `caller` kept the token of the start for one section of at
most ten minutes (ADR 0055). A longer run, or one that waits, went to
"re-authentication needed" at its first step after the section, also while
the person was still signed in. The specification wants long-running person
runs that renew their token per step, a delegation that the person grants
once with a fresh sign-in, and revocation that stops the runs within 300 s
and never lets a step run under another identity (FL-15, FL-17, D-09; FLO-29,
PLT-17, PLT-58, RE-15, RE-15a).

## Decision

1. **The delegation.** A person grants `flow.run` once, with a sign-in at most
   300 s old (`auth_time`; `fresh_login` otherwise). The offline token of the
   client `flow-engine` is sealed with AES-256-GCM, associated data
   `client_id‖sub‖id‖purposes`, and kept in `flow_delegation.delegations`
   (one active row per person; a new grant ends the old one as `replaced`).
   The key is a 32-byte file outside the database
   (`FLOW_DELEGATION_KEY_FILE`, default `/run/secrets/delegation.key`, the
   volume `flow-delegation-key` with `backup: exclude`); `key_id` is the
   start of its SHA-256. The database and the governance chain hold no token
   and no key. A database writer can neither move the material to another
   person or row nor widen its purposes: the seal does not open, and the
   schema allows only `flow.run`.
2. **Limits.** `FLOW_DELEGATION_IDLE_DAYS` / `FLOW_DELEGATION_MAX_DAYS`
   (`delegations.idle_days` / `delegations.max_days` of the platform),
   default 90 / 180 days, at most 365, idle never above the maximum age;
   under `kritis` default and ceiling 7 / 30 days. A value out of bounds stops
   the start. The values in force are reported by `Limits.report()` for the
   permission report.
3. **Renewal per step.** For every step of a person run to an OIDC resource,
   flow-control redeems the delegation under a row lock: refresh grant of
   `flow-engine` with `private_key_jwt`, the access token checked
   (`azp = flow-engine`, `sub` of the run, at most 300 s), the new offline
   token sealed and written back, then the exchange for the audience of the
   step (ADR 0056). No access token is stored, so a step after a wait has a
   token issued after the wait. Each redemption moves the idle end and is one
   entry `run_delegation.redeemed` with module, purpose and audience, and one
   `papaia.audit/1` row `delegation_redeemed`, without content.
4. **No delegation, no run.** With a delegation key a person run starts only
   with an active delegation of its person (409 `FLOW-DELEGATION-REQUIRED`).
   The run records the `sid` of the session it was started from.
5. **Re-authentication.** An expired delegation, one the IdP refuses
   (`invalid_grant`), or a session ended by `session_ended {sub, sid}` sends
   the run to `needs_reauth` before the call; no call reaches the target.
   After a new sign-in, and with an active delegation, the run continues at
   the step where it stopped; finished steps are not repeated.
6. **Revocation.** A lock of the person in the directory (reconciliation,
   at most every 300 s by default), the person ending the delegation, or an
   emergency stop ends the delegation (material deleted, RFC 7009 revocation
   at the IdP) and halts every unfinished run acting as the person: a
   running or waiting run pauses, a queued one or one waiting for a person is
   cancelled, all with error class `identity_revoked` and
   `identity_revoked_at` (migration `0016_identity_revoked.sql`). Nothing
   releases such a run: no kill switch, no approval round, no lifted
   restriction, no re-authentication, no review decision. A call that was
   on its way when the person was revoked goes to review as usual; the
   decision (occurred or not) only settles that call, and the run then ends
   as cancelled with `identity_revoked`. The assignment skips every run with
   `identity_revoked_at`, and the worker protocol checks the identity before
   every step of a person run, also one whose target asks for no subject
   token. A reactivated person grants a new delegation and starts a new run.
   A step that meets a revoked delegation halts the run the same way before
   the call. Ending a delegation that had already ended (replaced, expired)
   halts no run. The RFC 7009 call at the IdP is bounded (5 s per token);
   the local end does not wait for it.
7. **Holder.** The key and the renewal stay in flow-control, the only part
   of Flow that acquires tokens (AR-29, ADR 0056). Workers get per-step
   tokens only, as before.

## Consequences

- Person runs are no longer bounded by a ten-minute section where the
  delegation is configured; without the key, ADR 0055 applies unchanged.
- A revoked person's runs need a decision of the person responsible for the
  workflow; they never continue on their own.
- New error codes `FLOW-DELEGATION-REQUIRED` and `FLOW-PERSON-INACTIVE`, de/en.

## Open

- The grant page and its callback (`/auth/delegation/callback`, code flow with
  PKCE at `flow-engine`, `prompt=login`, `max_age=300`, `return_to`, `pk_idem`)
  are decided in ADR 0139. The endpoints of the personal area,
  `GET /me/delegations` and `DELETE /me/delegations/{id}` (also in the form per
  purpose `…/{id}/flow.run`), are served by flow-api and carried out by
  flow-control with `Revocation.by_person`: no fresh sign-in, the person's
  runs halt as in decision 6.
- The network entry of `papaia-lifecycle` (`POST /internal/lifecycle` over
  mTLS) and the revocation list of `papaia-security-state`; the effects are in
  `RunDelegations.end_session` and `Revocation.person_inactive`.
- The specification names the worker container as holder (ISB-P13); here the
  holder is flow-control (decision 7). The compose volume
  `flow-delegation-key` mounted only into the holder, and `post-restore`
  (new key, table emptied, offline sessions ended) follow with the deployment
  ticket.
- The task and the notification "sign in again" for a run in `needs_reauth`
  from an ended session (FLO-29-A2) use the existing re-authentication tasks.

## Addendum (2026-11-24): the check follows the delegation

The validator still applied the section of ADR 0055 to every `caller` run:
at most 600 s of step timeouts (`FLOW-IDENTITY-SECTION-TOO-LONG`) and no
waiting step outside a block `as: service` (`FLOW-IDENTITY-CALLER-WAITING`).
A workflow "webhook, step, approval by a second person, completion" started
by a person therefore needed a service account, although decision 3 already
renews the person's token per step, also after a wait (FLO-20).

1. **Setting.** `ValidatorSettings.delegated_person_runs`, off by default.
   On, a person run has no section: neither the sum of the step timeouts nor
   the hint `FLOW-IDENTITY-SECTION-LONG` applies, and `approval`, `wait` and
   `wait_signal` may stand in the person's steps; the run stays one person
   section (`sections` shows no service block). `batch` and `subflow` stay
   refused with `FLOW-IDENTITY-CALLER-WAITING`: their runs would need the
   delegation handed on, which this ADR does not decide. Every other rule
   of the identity (service blocks, `FLOW-IDENTITY-WEBHOOK-PERSON`, no
   schedule or event without a service account) is unchanged.
2. **Wiring.** The service decides the setting, never the definition or the
   request. flow-control turns it on when `FLOW_DELEGATION_KEY_FILE` is set
   (the holder, decision 7); flow-api, which holds no key, when
   `FLOW_DELEGATION_UPSTREAM` names that holder (ADR 0172). It is carried in
   `Environment.delegated_person_runs` (not part of the lock file) and used
   by the check, the plan, the lock and the loading of a deployment in both
   processes, by the test run and by the bundle import
   (`workflows.checks`). A definition planned at flow-api with the setting
   does not load at a flow-control without the key: the activation fails
   instead of running without the delegation.
3. **Refusal paths.** Unchanged and without fallback to a service identity:
   without the key the check refuses as before; at the start a person run
   needs an active delegation (409 `FLOW-DELEGATION-REQUIRED`, decision 4);
   a step after the wait whose delegation is missing, expired, refused by
   the IdP or sealed for another purpose sends the run to `needs_reauth`
   before the call (decision 5); a revoked one halts it with
   `identity_revoked` (decision 6).

## Addendum (2027-01-02): a start by the person is a use

The idle end moved only when a step redeemed the delegation (decision 3). A
workflow whose steps never ask for a token of the person left it unused: after
90 days it ended, although the person started runs every day, and then no run
started any more (decision 4). The grant page says something else: the
delegation is valid as long as the person uses workflows (ADR 0139).

1. **Rule.** A start the person makes is a use, also continuing a finished run
   at its failed step and a run as the owner that the owner starts. The start is
   already bound to the person: by the checked token, or by flow-api.
2. **A real renewal.** The IdP ends an offline session after an idle time of its
   own. So the start renews the offline token there, under the row lock and
   before the run exists, and moves the idle end. The access token is dropped.
   The entry is `run_delegation.redeemed` with the audience `flow-engine`.
3. **At most every 12 hours.** A later use, by a start or a step, makes the
   renewal unnecessary. 12 hours are less than the shortest idle time, one day.
4. **Refusals.** Only an IdP that says the offline session is over
   (`invalid_grant`, or that it holds no consent of the person) ends the delegation
   (`idp_refused`), for a start and for a step; the start is refused with 409
   `FLOW-DELEGATION-REQUIRED`. Before, such a run started and failed at its first
   step that needed a token, or never noticed. Every other error is one of the
   moment, also a wrong client key or too many requests: the delegation stays, the
   start goes on, a step is tried again. Before, every refusal in JSON with a
   status from 400 to 499 ended the delegation.
5. **An IdP that hangs holds no start up for long.** At most two starts renew at
   a time, and none waits for a renewal of somebody else: the others go on with
   the delegation as it is. After no answer no start asks for 60 seconds.
6. **A renewal runs to its end** when its caller is broken off: the IdP takes an
   offline token once, so the new one has to be written down. What is left: the
   IdP renews and its answer is lost on the way, or flow-control is restarted in
   that moment. Then the next renewal is refused, and the person grants the
   delegation again.
7. **A start by a module with the person's token counts as well;** Flow cannot tell
   whether the person is there. The maximum age bounds it.
8. **No use:** a start without the person. A schedule or an event of a workflow in
   mode `owner` would keep a forgotten delegation alive. Steps of such runs that
   redeem count as before. The grant page says that such a start does not count.

What the idle end protects stays: a delegation nobody uses ends after the same
days. What ends one in use is the maximum age, which a use never moves, and every
way of decision 6.
