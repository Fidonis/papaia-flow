---
adr: 0077
title: Approval tasks of runs, the operating calendar and escalation
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - approval
  - calendar
  - security
  - runtime
supersedes: null
superseded_by: null
---

# ADR 0077: Approval tasks of runs, the operating calendar and escalation

> Amended by ADR 0205 on 2026-12-17: the person who started a run, its
> initiator and the person it acts as decide its approval while
> `approvals.four_eyes` is off (flagged `selbstfreigabe`); while the setting
> is on, and always under `kritis`, they never do (`FLOW-APPROVAL-SELF`).

## Context

The step type `approval@1` was in the schema, the planner and the engine:
a run waited with reason `approval` and a deadline from `due`. Nothing
turned that wait into a task, and no API decided it. Assignees, quorum,
named outcomes, the form, deputies and escalation stages had no runtime.
The task list showed waiting approvals to operators, who may not decide
them.

The requirements are:

- **FA-07:** assignment to roles, persons or an expression; named outcomes;
  quorum; due date; deputy.
- **FA-37:** operating calendar per folder; due dates in working days and
  hours; reminder; escalation in several stages. A4 is the acceptance
  scenario.
- **SE-18:** rules for approvers.
- **SE-28:** deputies.
- **SE-48:** decision only in a session or with a token that carries
  `flow:approval.decide`; bound to digest and parameter hash.
- **SE-57:** evidence of each decision.
- **T-19, T-26:** the threats these rules answer.

The units `bd` and `bh` were counted as plain days and hours. The planner
cannot count working time correctly: it plans with the start of the run as
"now", not the start of the wait.

## Decision

### 1. Operating calendar

A calendar has three parts:

- a time zone;
- working intervals per weekday;
- holidays.

It is set per folder (`POST /calendars`, administrator, recorded in the
governance chain). The nearest folder above a run's folder wins. Every other
folder uses the installation default: Monday to Friday, 08:00 to 17:00, in
`FLOW_TIMEZONE` (default `Europe/Berlin`), with the holidays of
`FLOW_HOLIDAYS`.

How durations are counted:

- `bh` counts time inside working intervals only. The count runs in elapsed
  time, so a change of daylight saving time moves nothing.
- `bd` first moves a start outside working time to the next working start.
  It then goes the given number of working days forward and keeps the local
  time of day. A shorter target day clamps the time to its end.
- Every other unit stays plain elapsed time.

### 2. Due times in working time

For a `wait` or an approval `due` in `bd` or `bh`, the planner sets no
timer. It marks the step plan with `calendar: true`; the engine allows a
timer without seconds only with this mark.

flow-control then reads the exact start of the wait from the run journal
(`waits()`). It sets the due time from the folder's calendar
(`set_wait_due()`), but only while the run still waits at that step. The key
`calendar` is written into a plan only when it is set, so the previous
version can still read the plans during a rolling upgrade (AR-28).

### 3. Approval tasks

In each round, flow-control turns every new approval wait into a task with:

- the assignees: persons, the persons the `expression` evaluated to, and the
  groups named in `roles`;
- the outcomes and the quorum;
- the deployment digest;
- the parameter hash: SHA-256 over the evaluated configuration of the step,
  which is what the person is shown;
- the escalation stages, each due in working time from the start of the
  wait.

When the run reaches the step again, the new wait is a new task, and the old
one is closed (T-26).

**Roles.** A role names an IdP group: either its full path (`/sales/clerk`)
or, without a slash, the last segment of the path (`clerk`).

**Seeing a task.** Only assignees can read a task (`GET /approvals/{id}`),
and they also need a binding that reaches the folder. For anyone else the
task does not exist (SE-10). The task list shows each person their own open
tasks. It shows no run data, not even the evaluated title, because the title
may contain run data. Operators no longer see approvals as their tasks.

### 4. A decision

`POST /approvals/{id}/decision` with `outcome`, `parameter_hash` and an
optional `form`. It is accepted only when all of these hold:

1. The token carries the scope `flow:approval.decide` (SE-48 b). Otherwise
   the answer is `FLOW-APPROVAL-SCOPE-REQUIRED`.
2. The token belongs to a person.
3. The person is an assignee directly or by group. A deputy acts with
   `on_behalf_of` under an active delegation (SE-28). The delegator must be
   the assignee; their groups come from the person directory.
4. Neither the person nor the deputy caused the run
   (`FLOW-APPROVAL-SELF`), while the four-eyes setting `approvals.four_eyes`
   (E-18) is on or the profile is `kritis` (ADR 0205). Excluded are the
   person who started it, its initiator and, for a run that acts as a
   person, that person (D-06). No role lifts it (FL-16, KE-24): it holds
   for `flow-admin`, and a deputy inherits it from the person they stand in
   for. While the setting is off, such a person decides and the vote is
   flagged `selbstfreigabe` (amended by ADR 0205).
5. The parameter hash equals the task's (`FLOW-APPROVAL-STALE`, T-26).
6. The outcome is one of the step's outcomes.
7. The form is valid against the step's form schema.

Each person has one vote: a person who voted in their own name or as a
deputy, and a person whose slot a deputy filled, votes no more on that task
(`FLOW-APPROVAL-ALREADY-DECIDED`, FLO-30-A3). An approval lends no rights:
there is no run identity `approver` (RE-58); a step that needs rights after
an approval runs as `service` with a declared `svc-flow-<purpose>`.
Every vote writes, in the same transaction, an
immutable evidence row (SE-57) with:

- slot `task:<step>`;
- the outcome;
- the person, and the deputy if one acted;
- the digest and the parameter hash;
- business key `run/<id>`.

When an outcome reaches the quorum, the run continues with
`{decision, form, decided_by}`. `form` is the form of the deciding vote.
The engine signals only the wait at the task's position, so a late decision
can never answer a later approval of the same run. After delivery the forms
are removed from the votes: they are run data.

### 5. Escalation

Each due stage is fired once and recorded in the governance chain
(`approval.escalated`):

- `remind` marks the task as reminded.
- `add` adds persons and groups to the assignees.
- `then: cancel` cancels the run.
- `then: reject` ends the task with the step's reject outcome (`reject` or
  `rejected`).

The `due` deadline fails the approval step with class `timeout`
(ADR 0107, which replaces the earlier `timed_out`).

### 6. The IdP

`flow-idp setup` creates the client scope `flow:approval.decide` and assigns
it as an optional scope to the clients in `decision_clients`. On every run it
removes the scope from every other client, the chat client included. This
enforces "chat and assistant clients never get this scope" in the realm,
not only by convention.

The MCP surface keeps having no decision tool (T-19).

## Consequences

- **Positive:**
  - FA-07 and FA-37 work end to end;
  - A4 runs with a virtual clock over a weekend and a holiday;
  - every decision is bound, separated from the starter and evidenced.
- **Negative:**
  - A reminder only marks the task and the chain. Sending it as mail or
    chat waits for the notification channels (`notify`, M4 WP3).
  - A role is a group name, not a folder role. This keeps one meaning but
    requires the groups to exist in the IdP.
- **Open:**
  - the decision page in the product console (M3 console work), with
    session, CSRF protection and a fresh sign-in (`max_age`);
  - bulk decisions (FA-38).

## References

- FA-07, FA-37, FA-38, SE-10, SE-18, SE-28, SE-48, SE-57, T-19, T-26, AR-28
- FL-16, FLO-30, KE-24, E-18, RE-58 (no self-approval, no exception)
- ADR 0058 (delegation), ADR 0067 (evidence retention), ADR 0064

## Addendum (2026-11-26): persons, groups and roles are three kinds

FL-16 and FLO-30 let an approval name a person, a group or a role. Section 3
took `roles` for the names of IdP groups. The bundled provider gives persons
realm roles and no groups, so a step for the role `flow-reviewer` reached
nobody: the task lists of the reviewers stayed empty, and the run waited
without a word.

**Three kinds, matched apart.** `assignees` (and an escalation's `add`, and
the review of a checked pass) take `persons`, `groups` and `roles`:

- `persons` names person ids;
- `groups` names directory groups, by full path (`/sales/clerk`) or, without
  a slash, by the last segment of the path (`clerk`), as section 3 said for
  roles before;
- `roles` names roles of the installation, matched exactly.

A role never matches a group of the same name, and a group never matches a
role. The task keeps the three lists apart (`approval_tasks.roles`), and each
vote records how the person was an assignee (`approval_votes.assigned_as`:
`person`, `group` or `role`, in that order).

**Where the roles of a person come from.** Where the directory records the
roles of a person (the bundled provider: the directory sync reads the
person's effective realm roles), those decide, whatever the token still says.
A role taken at the provider no longer reaches the person after the next
reconciliation; `flowctl persons add|set|remove` reconciles at once, and a
change is recorded in the chain (`person.roles_changed`). Where the directory
records none (SCIM, or no directory with an external issuer), the roles of
the signed token decide. `persons.roles` NULL means "not recorded", never
"no roles": such a person may hold any role through the token. A deputy is checked with the delegator's groups and
roles from the directory, never with their own. Check identities hold no
role. While four eyes are on, the starter of a run never decides it, with
any role, flow-admin included (FL-16), and the task list does not offer it
to them; while off, the starter decides it like any assignee (ADR 0205).

**One check everywhere.** The task list, the read of a task, a decision and
the notice of a new task use the same match. A person outside all three
kinds gets `FLOW-APPROVAL-NOT-ASSIGNED`.

**Roles a directory does not record (SCIM).** Only the token says who holds
a role, so the directory cannot expand a role to persons. A step for a role
is then reachable for every check (release, the unreachable mark), and the
task is on the task list of each person whose token carries the role. A
notice cannot name those persons: the notice of a role task records the
warning `roles_unchecked` and tells nobody by name, never the starter as
"nobody reached"; a `notify.to` with roles tells only the persons and groups
it also names, and otherwise the starter as for every notice that reaches
nobody. Where notices matter under SCIM, name a group or persons.

**Checked before release.** A plan, a submission, an activation and the
editor compare the assignees with the installation:

- a role that is no role of Flow (the realm roles of the access check and
  the person roles of the console) is an error
  (`FLOW-APPROVAL-ASSIGNEE-UNKNOWN`); other roles of the realm, such as its
  default composite roles that the directory records for every person, never
  name who decides;
- with a directory, an unknown group or person is that error too, and a step
  whose literal assignees reach no active person other than a starter is an
  error (`FLOW-APPROVAL-ASSIGNEE-NOBODY`);
- without a directory, an unknown group is a warning that names it
  (`FLOW-APPROVAL-GROUP-UNCHECKED`); a person id is not checked;
- with a directory that does not record the roles of active persons (SCIM),
  a role of Flow that no person is recorded with is a warning that says only
  the token decides and notices do not name its persons
  (`FLOW-APPROVAL-ROLE-UNCHECKED`), never `FLOW-APPROVAL-ASSIGNEE-NOBODY`.

A value with an expression is decided at run time and not checked.

The editor asks flow-api (`POST /workflows/assignees`, right `EDIT_DRAFT`,
the definition at most the size of a draft). As with a plan, any author may
learn from the answer whether a person id or a group is known to the
directory and whether a step reaches an active person; never who is in a
group. This is accepted: an author has to name real deciders, and the plan
and the bundle import already answer the same.

**Reaching nobody later.** When every person of an open task is removed or
locked later, flow-control marks the task (`unreachable_at`), records
`approval.unreachable` in the chain and tells the person who released the
workflow and its deputy once. The run page names the step, the roles and the
groups in plain words. The mark clears when a person is reachable again.
The reach of all open tasks is one query per round of flow-control. A task
of the check group `/flow-check` is never marked: the check identities of
the smoke test reach it through their token and are never persons of the
directory (ADR 0176).

**Migration.** Definitions that named groups under `roles` name them under
`groups`; the shipped templates do so. A stored task with no `roles` matches
by persons and groups as before. An active deployment whose `roles` meant
groups changes meaning with the upgrade: its next tasks look for roles. The
upgrade does not rewrite released definitions, so the operator changes such
definitions to `groups` and releases them again (CHANGELOG, handbook); until
then the release check refuses the unknown role on any new submission, and a
waiting task that reaches nobody is marked as above.

Section 3's sentence "A role names an IdP group" and the consequence "A role
is a group name, not a folder role" are replaced by this addendum.

## Addendum (2026-12-26): a task that names a person is theirs to open

Section 3 asked every assignee for a binding that reaches the folder. The
task list never did: it shows a person every task assigned to them. A person
an author named, and the release check accepted, saw the task in the list and
got `FLOW-APPROVAL-NOT-ASSIGNED` on its page until someone bound them to the
folder as a viewer, which also showed them every workflow of that folder.

The assignment is the right to the one task. A task that names the person by
id, or a group of theirs by its full path (`/sales/clerk`), is opened and
decided without a binding on the folder. It shows what the step shows and
nothing else of the folder.

A group named by its last segment (`clerk`) and a role match several entries
of the directory, also ones the author did not mean. For these the binding
that reaches the folder is still required, as before.

The answer for anyone else is unchanged: the task does not exist (SE-10).
