---
adr: 0214
title: A workflow that starts by itself may run as its owner, under the owner's delegation
status: Accepted
date: 2026-12-23
deciders:
  - WilhelmSebastian
tags:
  - identity
  - delegation
  - release
supersedes: null
superseded_by: null
---

# ADR 0214: A workflow that starts by itself may run as its owner

> Amends ADR 0011 (the fallback "`owner` is not offered"), ADR 0133
> (schedule and event runs act as a service account only), ADR 0137
> (the delegation serves runs the person starts) and ADR 0152 (slots of a
> release). ADR 0209 (`svc-flow-events`) stays as it is for runs under an
> account.

## Context

A person who wants "read my mail every morning at 07:00 and prepare
answers" today needs a service account: a schedule or an event without one
is refused (`FLOW-SCHEDULE-NO-SA`, `FLOW-EVENT-NO-SA`). The account must be
set up by the administration of Flow, granted for use, and a second person
consents at release (ADR 0152). For work on the person's own mailbox,
calendar or files this is the wrong tool: the account would need the
person's data, and the person cannot do it alone.

ADR 0011 deferred the mode `owner` until a renewable authorisation of the
person exists. ADR 0137 gave it: the delegation "Vollmacht für Ihre
Abläufe", a sealed offline token of `flow-engine`, redeemed for every step,
ending with the person's lock, the person's own end, or after at most 180
days (90 idle).

## Decision

1. **Mode `owner`.** `run_as: {mode: owner}` runs every step as the owner
   of the workflow (decision 2), as a person run (`identity_kind = person`,
   `subject` and `started_by` the owner). It is allowed with every trigger
   that starts by itself: `schedule/*` and the events of providers and
   add-ons. `FLOW-SCHEDULE-NO-SA` and `FLOW-EVENT-NO-SA` do not apply to
   it. It is offered only where the delegation is configured
   (`delegated_person_runs`); without it the mode stays refused with
   `FLOW-IDENTITY-MODE-UNAVAILABLE`.
2. **Who the owner is.** The owner is the person who submitted the release
   that is active, not the first author and not a person named in the data
   of an event (FLO-28-A6). Submitting a release of a workflow in mode
   `owner` is the consent "this runs under my account"; a submission by a
   service (CI) is refused. The owner is stored with the deployment when it is
   activated (`flow_api.deployments.run_owner`, migration 0051) and read
   from there for every start; a rollback keeps the submitter of the
   release it returns to. It never follows later changes of folders,
   shares or deputies. A change by another person needs a new release,
   submitted by a person who then lends their own account. A cosmetic change (adopted without review, ADR 0048)
   keeps the owner of the active release.
3. **Starts by persons.** A manual or form start of a workflow in mode
   `owner` is allowed to the owner only (for a test run); anyone else gets
   `FLOW-OWNER-ONLY`. A person webhook (`webhook@1`), an external webhook
   (`webhook/*`) and a start by another workflow (`workflow@1`) are refused
   by the validator: they would let a third party act as the owner.
4. **No delegation, no start.** Submission and activation need an active
   delegation of the owner (`FLOW-DELEGATION-REQUIRED`). Before each start
   the owner must be active in the directory and hold an active delegation;
   otherwise no run is created, the start is recorded as refused
   (`FLOW-OWNER-DELEGATION-MISSING`), and the owner and the deputy of the
   workflow (ADR 0167) get one notice per workflow and day.
5. **Steps.** The steps of an owner run get their tokens as the steps of a
   person run (ADR 0137 decision 3): the delegation is redeemed per step.
   An owner run has no session (`sid`): the owner's sign-out ends no owner
   run; the end of the delegation, a lock of the person and an emergency
   stop halt it as every person run (ADR 0137 decision 6). An expired or
   refused delegation sends the run to `needs_reauth`; the owner gets the
   existing re-authentication task and a notice, the deputy a copy.
6. **What may wait.** Waiting steps (`approval`, `wait`, `wait_signal`)
   are allowed, as for a caller run with delegation. `batch` and `subflow`
   stay refused, because the delegation is not handed on (ADR 0137,
   addendum 1). A run as the owner has no section `as: service`: it acts
   as one person from start to end.
7. **Release.** Level H, as every mode other than `caller` (`risk.py`); no
   slot `service_account`, the owner's consent is the submission.
8. **Storage.** Migration 0025 of the execution layer lets
   `flow_exec.runs` hold a person run with `trigger_kind` `schedule` or
   `event` when `run_mode = 'owner'`; migration 0052 adds the notices
   `owner_delegation_missing` (no run, one per workflow and day) and
   `owner_reauth` (one per run).
9. **The console.** "Wer führt den Ablauf aus? Ich, unter meinem Konto"
   writes `caller` while all triggers are started by persons and `owner`
   as soon as a trigger starts by itself. The grant page names both: runs
   the person starts and workflows that start by themselves under the
   person's account.

## Consequences

- A person can automate work on their own data without an account and
  without the administration of Flow.
- What an owner run may do is bounded by what the owner may do, at every
  step, and ends with the owner's delegation or lock.
- A schedule of a person who leaves stops at the lock; the deputy is told
  and decides on a new release under another person or an account.
- New codes `FLOW-OWNER-ONLY` and `FLOW-OWNER-DELEGATION-MISSING`, de/en.

## Open

- Handing a workflow over to another owner without a new release.
- Showing the owner's runs beside the delegation. "Mein Bereich" of the
  standalone edition lists the workflows that run as the person
  (`GET /me/owner-workflows`); the personal area of the platform may use the
  same operation.
