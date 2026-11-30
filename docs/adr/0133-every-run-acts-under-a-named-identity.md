---
adr: 0133
title: Every run acts under a named identity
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

# ADR 0133: Every run acts under a named identity

> Amends ADR 0123, decision 6: the shipped templates S2 and S4, which events
> of the archive start, run as `svc-flow-events` instead of `flow-sa-office`.

## Context

A run kept `run_mode` and, for a run a person started by hand, `started_by`.
Whom a run acted as was read from the definition at the time of each step;
the run itself named nobody. An event started a run without any check of
the workflow's identity, and a start through the API, a retry, a chunk of a
batch, a subflow or a replayed event could create a run that named no
identity at all. Service identities were named `flow-sa-<purpose>`, a form
the platform's naming register does not know; the register reserves
`svc-<module>-<purpose>` for service accounts.

The specification requires that every run acts as a named person or as a
declared service account, and that a start without one creates no run
(FL-14, D-06; FLO-28, PLT-15).

## Decision

1. **The run identity record (D-06).** Every start carries
   `trigger` (`manual`, `form`, `webhook`, `schedule`, `event`, `module`),
   `identity_kind` (`person` or `service`), `subject` and the initiator
   (`module_azp`, `sub`). The subject is the person's `sub` or a service
   account `svc-flow-<purpose>`; it is never empty and never a collective
   value such as `system`. A person never acts in a `schedule` or `event`
   run. The record lives in `papaia_flow_engine.run_identity`.
2. **No run without it.** The execution layer refuses a start without an
   identity before it touches the database (`FLOW-RUN-IDENTITY-MISSING`,
   plain text "Dieser Lauf hat keine benannte Identität und wird nicht
   gestartet."). `RunStart` checks that the identity agrees with the run
   mode and, for a person, with `started_by`; flow-control checks the same
   on the command socket. Migration 0014 stores the record in
   `flow_exec.runs` with a check constraint; runs and run listings show it as
   `identity`. Runs started before the migration show `null`.
3. **Where the identity comes from.** A `service` run acts as
   `run_as.identity`; a `caller` run as the person who started it. A module
   that starts a run for a person (token `azp` other than a client of Flow)
   is the initiator with trigger `module`, never the identity. An event never
   decides the identity: a document owner in it is data (FLO-28-A6).
   Retries keep the account of a service run and act as the retrying person
   in a person run; a chunk of a batch acts exactly as its parent; a subflow
   and a failure handler act as their own declared account. A run without a
   recorded identity is not continued under a guessed one
   (`no_identity`). There is no fallback to another identity.
4. **Schedules and events need a service account.** The validator refuses a
   schedule trigger without a declared account with `FLOW-SCHEDULE-NO-SA`
   ("Zeitgesteuerte Abläufe brauchen ein Dienstkonto") and an event trigger
   with `FLOW-EVENT-NO-SA`, at submission and at activation. An event of such
   a workflow that still arrives starts no run: the consumer records
   `refused_identity` with the code in the provider audit, so it is counted
   and logged (FLO-28-A3).
5. **Service accounts are `svc-flow-<purpose>`.** `run_as.identity` must
   match `^svc-flow-[a-z][a-z0-9-]{0,53}$` (`FLOW-IDENTITY-SERVICE-NAME`).
   Runs started by events of add-ons use `svc-flow-events`; every other
   purpose declares its own account (ISB-B18). The templates, examples and
   the development stack use the new names.

## Rejected

- **A default account for runs without one.** It would be the collective
  identity the requirement forbids and would hide a missing declaration.
- **Deriving the identity from the definition at each step only.** The run
  would still name nobody, and a changed or missing deployment would change
  whom a running run acts as.
- **Accepting `flow-sa-*` next to `svc-flow-*`.** Two forms for one thing,
  one of them outside the naming register.

## Consequences

- Deployments whose `run_as.identity` is not `svc-flow-<purpose>` no longer
  validate and start no runs until they are redeployed with a renamed account
  (upgrade notes in the CHANGELOG). The service clients in the identity
  provider must be renamed in the same way.
- `RunStart`, `RunView` and `RunSummary` carry the identity; the
  `Interpreter.run_start` call names its trigger. `Consumer` and
  `Catalog.replay_start` take an `identify` callback
  (`Interpreter.subscription_identity`).
- New error codes `FLOW-RUN-IDENTITY-MISSING`, `FLOW-SCHEDULE-NO-SA`,
  `FLOW-EVENT-NO-SA`, `FLOW-IDENTITY-SERVICE-NAME` (de, en); resume refusal
  `no_identity`.

## Open

- Webhook triggers with a person's token (FLO-28-A4 a) and the HMAC-signed
  service variant (b) are not part of this change; a `caller` workflow with
  a webhook trigger stays refused (`FLOW-IDENTITY-SERVICE-REQUIRED`).
- Notifying the responsible person when an account is locked (FLO-28-A5)
  and the declaration of accounts in `exposes[].service_accounts` with
  owner and deputy (PLT-15, sicherheit §1.9) follow with the delegation and
  manifest work.
- The step records (`steps[]` of D-06 with `azp`, `audience`, `token_iat`)
  are not stored per step yet.
