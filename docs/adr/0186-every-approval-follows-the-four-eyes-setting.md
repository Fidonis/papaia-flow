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

> Amends ADR 0048, 0050, 0058, 0060, 0076, 0100, 0114, 0117, 0118, 0120,
> 0122, 0141, 0151, 0152 and 0174 where they keep a second person whatever
> the setting says. Platform issue Fidonis/papaia#808.

## Context

ADR 0151 let the author review the own version while the platform setting
`approvals.four_eyes` (E-18) is off, and ADR 0141 did the same for the
release of catalog entries. Several approvals kept a second person whatever
the setting says: a version or link function that writes or sends data from
the class `confidential` up, the draft of an unsigned bundle, the designated
slots of a release, one person per release, provider registrations,
publisher keys, connection versions, lookup tables, settings of a workflow,
notification channels, the resumption of a suspended link and the
confirmation of a break-glass activation. An installation with one
administrator could complete none of these: no tool that writes could be
released, no provider registered, no emergency access to payloads given.

The owner decided (Fidonis/papaia#808): `approvals.four_eyes` is the one
switch for every approval of the platform. `off` (the default outside
`kritis`): the person who asked may approve alone, and the audit row of the
approval carries `selbstfreigabe: true`. `on`: a second person is needed.
Profile `kritis`: always on. No approval keeps a hard rule for two persons,
also not for data from the class `confidential` up.

## Decision

1. **One decision point.** `papaia_flow_services.four_eyes.person_rule`
   decides the person of every approval of flow-control and flow-api: an
   approver who asked for the object (proposer, submitter, author,
   registering, activating or suspending person) or already decided it is
   refused while four eyes are on and allowed while they are off, flagged
   `selbstfreigabe`. The release rules of `papaia_flow_release.approval`
   (`second_person`, `self_review`, `refusal`) follow the same setting:
   `second_person` names `four_eyes` only, `self_review` refuses an author
   only while it is on, and `refusal` drops `own_work` and `same_person`
   while it is off. The error codes of the "on" case stay as they are
   (`FLOW-REVIEW-SELF`, `FLOW-ACCESS-OWN-WORK`, `FLOW-*-SAME-PERSON`,
   `FLOW-ACCESS-SECOND-PERSON`).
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
   `decide_provider`, `decide_publisher`, `decide_lookup` and
   `decide_settings` (from the answer's `selbstfreigabe`). A release shows a
   decision of an author, or of a person in several slots, as "selbst
   geprüft".
5. **Database.** Migration `0049_approvals_follow_four_eyes.sql` drops the
   checks that refused this in the table (`release_decisions` unique per
   person, `lookup_tables` and `workflow_settings` decided by the proposer);
   access migration `0019_breakglass_confirmation_follows_four_eyes.sql`
   drops the check that the confirming person is not the activating one.
   flow-control and flow-api refuse these decisions while four eyes are on.

## Not covered

- **Run approvals** (`approval@1`, FL-16, FLO-30, KE-24, ADR 0077) keep
  their rule: the person who started a run, its initiator and the person it
  acts as never decide its approvals. A run approval is a step of the
  workflow's own process, whose assignees the workflow names; it is not an
  approval of the platform, and nothing blocks an installation with one
  administrator there. Whether the owner wants this rule to follow the
  setting too stays open (Fidonis/papaia#808).
- **Delegations**: a person never stands in for themselves; this is no
  approval.

## Rejected

- **Keeping the `confidential` exception.** The owner decided against it:
  an installation that wants two persons for such data switches four eyes
  on or runs `kritis`.
- **A setting of Flow per approval type**: E-18 and OPS-18-A3 allow the one
  setting of the platform catalog only; one administrator would have to
  find and flip each of them.
- **Comparing the confirming person in the matrix against the setting in
  force**: the matrix has no setting, and a second reader of the record for
  every payload read adds nothing the confirmation did not decide.

## Consequences

- With the default `off`, one administrator completes every approval of
  Flow alone; each such decision is audited as `selbstfreigabe`. Who wants
  two persons sets `approvals.four_eyes: on` in the core or runs `kritis`.
- Two forward-only migrations, no new error code, no new chain action, no
  new client, scope, role, network or volume.
- The error texts of the "same person" codes name the four-eyes rule;
  `docs/operations/security-profile.md`, `docs/operations/console.md`,
  `docs/operations/links.md`, `docs/providers/handbook.md`,
  `docs/providers/handbuch.md`, the add-on README and `.env.example`,
  `docs/traceability.md` and the change log follow.
