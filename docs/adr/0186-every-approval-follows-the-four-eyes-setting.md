---
adr: 0186
title: Every approval of Flow follows the four-eyes setting
status: Accepted
date: 2026-12-16
deciders:
  - WilhelmSebastian
tags:
  - governance
  - releases
  - security
supersedes: []
superseded_by: null
---

# ADR 0186: Every approval of Flow follows the four-eyes setting

> Amends ADR 0048, 0050, 0058, 0060, 0076, 0077, 0100, 0114, 0117, 0118,
> 0120, 0122, 0141, 0151, 0152 and 0174 where they keep a second person
> whatever the setting says. Platform issue Fidonis/papaia#808.

## Context

ADR 0151 let the author review the own version while the platform setting
`approvals.four_eyes` (E-18) is off, and ADR 0141 did the same for the
release of catalog entries. Several approvals kept a second person whatever
the setting says: a version or link function that writes or sends data from
the class `confidential` up, the draft of an unsigned bundle, the designated
slots of a release, one person per release, provider registrations,
publisher keys, connection versions, lookup tables, settings of a workflow,
notification channels, the resumption of a suspended link, the
confirmation of a break-glass activation and the approval step of a run
(`approval@1`). An installation with one
administrator could complete none of these: no tool that writes could be
released, no provider registered, no emergency access to payloads given.

The owner decided (Fidonis/papaia#808): `approvals.four_eyes` is the one
switch for every approval of the platform. `off` (the default outside
`kritis`): the person who asked may approve alone, and the audit row of the
approval carries `selbstfreigabe: true`. `on`: a second person is needed.
Profile `kritis`: always on. No approval keeps a hard rule for two persons,
also not for data from the class `confidential` up, and also not the
approval step of a run: `approval@1` follows the setting without exception.

## Decision

1. **One decision point.** `papaia_flow_services.four_eyes.person_rule`
   decides the person of every approval of flow-control and flow-api: an
   approver who asked for the object (proposer, submitter, author,
   registering, activating or suspending person, or the person who caused a
   run) or already decided it is
   refused while four eyes are on and allowed while they are off, flagged
   `selbstfreigabe`. The release rules of `papaia_flow_release.approval`
   (`second_person`, `self_review`, `refusal`) follow the same setting:
   `second_person` names `four_eyes` only, `self_review` refuses an author
   only while it is on, and `refusal` drops `own_work` and `same_person`
   while it is off. The error codes of the "on" case stay as they are
   (`FLOW-REVIEW-SELF`, `FLOW-ACCESS-OWN-WORK`, `FLOW-*-SAME-PERSON`,
   `FLOW-ACCESS-SECOND-PERSON`, `FLOW-APPROVAL-SELF`). A setting that cannot
   be read counts as on (fail closed).
2. **What follows the setting.**
   - Releases: an author decides any slot of the own version, also a
     designated slot (`data_owner`, `dpo`, `works_council`,
     `service_account`) and the confirmation of a promotion; one person may
     fill several slots, in their own name or as a deputy. The designation of
     the slot is checked either way. flow-api leaves the own-work rule of the
     matrix to flow-control for every slot and the promotion confirmation.
   - Links of add-ons: no function keeps a second person for its data
     class; the person who suspended a link may resume it.
   - Provider registrations, publisher keys, connection versions, lookup
     tables, settings of a workflow and notification channels: the proposer
     or creator decides, and one person may fill both slots of a connection
     version.
   - Break-glass: the activating person may confirm the access to payloads.
     flow-api decides with the value flow-control recorded in
     `flow_api.four_eyes` (on while nothing is recorded). The matrix needs a
     confirmation and no longer compares its person: who may confirm was
     decided when it was given, so a confirmation given while four eyes were
     off holds until the activation ends (at most four hours) also when the
     setting is switched on in between.
   - Run approvals (`approval@1`, FL-16, FLO-30, KE-24, ADR 0077): the
     person who started the run, its initiator and the person it acts as
     (`approvals.excluded`) decide its approval step like any other
     assignee, in their own name or through a deputy who fills their slot;
     a deputy who caused the run may also decide for somebody else. The
     assignment of the step is checked either way, and one vote per person
     stays (FLO-30-A3). flow-control decides with the setting it follows;
     flow-api lists such a task to the starter and to the starter's deputy
     with the value flow-control recorded (on while nothing is recorded).
     While off, the starter is also told about the task and counts as a
     person who can decide it, so the task is not marked unreachable.
3. **What stays.** Roles and designations, the rights matrix, fresh
   sign-ins, time limits, reasons, the digest a person read, the LLM gate,
   the ceiling and the switch of the release at install (FLO-58), and every
   chain entry and platform row stay as they are. The draft of an unsigned
   bundle and a release that names a service account still need a release
   before their first activation (ADR 0114, ADR 0152); who approves it
   follows the setting. A deputy still never acts for themselves
   (`delegate <> delegator`).
4. **Audit.** Each such decision carries `selbstfreigabe: true` in its chain
   entry and so in its `papaia.audit/1` row (ADR 0151, item 4): in
   `release.decided`, `link.released`, `link.approved_at_install`,
   `connection.approved`/`connection.decided`, `channel.decided` and
   `breakglass.payload_confirmed`, and in the outcome entry of the commands
   `decide_provider`, `decide_publisher`, `decide_lookup`,
   `decide_settings` and `decide_approval` (`approval.decided`, from the
   answer's `selbstfreigabe`). A release shows a
   decision of an author, or of a person in several slots, as "selbst
   geprüft".
5. **Database.** Migration `0049_approvals_follow_four_eyes.sql` drops the
   checks that refused this in the table (`release_decisions` unique per
   person, `lookup_tables` and `workflow_settings` decided by the proposer);
   access migration `0019_breakglass_confirmation_follows_four_eyes.sql`
   drops the check that the confirming person is not the activating one.
   flow-control and flow-api refuse these decisions while four eyes are on.
   No table check compares the voter of a run approval with the persons who
   caused the run, so `approval@1` needs no migration.

## Not covered

- **Delegations**: a person never stands in for themselves; this is no
  approval.

## Rejected

- **Keeping the `confidential` exception.** The owner decided against it:
  an installation that wants two persons for such data switches four eyes
  on or runs `kritis`.
- **A setting of Flow per approval type**: E-18 and OPS-18-A3 allow the one
  setting of the platform catalog only; one administrator would have to
  find and flip each of them.
- **Keeping run approvals (`approval@1`) out of the setting.** A first
  version of this decision kept them hard because the workflow names their
  assignees. The owner decided that `approval@1` follows the setting too:
  an installation with one person could otherwise not complete a workflow
  that asks its starter for an approval, and one switch is easier to
  explain than one with an exception.
- **Comparing the confirming person in the matrix against the setting in
  force**: the matrix has no setting, and a second reader of the record for
  every payload read adds nothing the confirmation did not decide.

## Consequences

- With the default `off`, one administrator completes every approval of
  Flow alone; each such decision is audited as `selbstfreigabe`. Who wants
  two persons sets `approvals.four_eyes: on` in the core or runs `kritis`.
- Two forward-only migrations (none for run approvals), no new error
  code, no new chain action, no new client, scope, role, network or
  volume.
- The error texts of the "same person" codes name the four-eyes rule;
  `docs/operations/security-profile.md`, `docs/operations/console.md`,
  `docs/operations/links.md`, `docs/providers/handbook.md`,
  `docs/providers/handbuch.md`, the add-on README and `.env.example`,
  `docs/traceability.md` and the change log follow; so do the text of
  `FLOW-APPROVAL-SELF`, ADR 0077, the stand-alone handbook and the
  checkpoint "self-approval" of the smoke test, which accepts a flagged
  self-approval of the own run while four eyes are off.
