---
adr: 0176
title: The check folder the library hides
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - access
  - governance
  - operations
supersedes: []
superseded_by: null
---

# ADR 0176: The check folder the library hides

> The smoke keeps its workflows, runs and tasks in one marked folder, the
> „Prüfordner“, instead of deleting them. The folder exists once, at a fixed
> path, and never changes. Only the check grant opens it, and a principal
> with the check grant acts nowhere else. The library, find, the start page
> data, the inventory, the counts and the run statistics leave it out; an
> administrator lists it with `include_check=true`. Every write in it keeps
> its entry in the governance chain and names the folder kind.

## Context

FLO-20-A3 asks that persons, workflows and connections count the same
before and after the smoke: test objects are removed or kept "in einem
gekennzeichneten Prüfordner, der in der Bibliothek ausgeblendet ist". A
workflow cannot be deleted in Flow, only retired (ADR 0156), and a run or an
entry of the governance chain is never removed before its retention ends.
Deleting the objects of a smoke would need a delete path that the audit
chain and the retention rules exclude on purpose. The library had no folder
that is hidden, and every listing showed every folder the caller may see.

## Decision

1. **One check folder.** The access migration `0017_check_folder.sql` adds
   the column `kind` (`regular`, `check`) to `flow_access.folders` and
   creates the check folder `/pruefordner` (shown as „Prüfordner“) below the
   root. Constraints and a trigger keep it fixed: exactly one folder of kind
   `check`, at that path; it is not renamed, moved, deleted or made a
   parent, and no other folder lies at or below its path.
2. **No workflow moves in or out.** Every deployment of a workflow lies
   inside the check folder or every one lies outside: the API answers
   `FLOW-ACCESS-CHECK-FOLDER` (403) to a move or a draft that crosses the
   border, to whom sees the workflow; the migration
   `0046_check_folder_workflows.sql` refuses it in the database for every
   writer. Anybody who does not see the workflow gets the refusal of the
   rights, as before, so its existence is not revealed.
3. **The check grant is the only right in it.** `flow_access.check_grants`
   names a person or an IdP group per environment. The migration gives the
   group `/flow-check` the grant in every environment: the check persons of
   the smoke and the check accounts of an external issuer carry that group
   and nothing else, and nobody else carries it, whatever a token says
   (`check_identity.py`). In the check folder the decision drops every
   binding, share and break-glass activation of the principal and gives a
   principal with the check grant the reach of an owner and a reviewer of
   the folder, with the roles of the grant (`CHECK_ROLES`: `flow-user`,
   `flow-author`, `flow-reviewer`) in place of the realm roles of its token:
   it builds, submits, approves the work of the other check person and
   runs. Nothing
   else reaches into it, also not an installation-wide rule (auditor,
   administrator), so the API answers 404 there. No binding, share,
   designation or delegation names the folder (store and database).
4. **The check grant reaches nothing else.** A principal with the check
   grant is a check identity of the smoke. Two functions enforce it: the
   decision on a target (`decide`) refuses every action outside the folder,
   even with a binding or a realm role; the route gate (`capable`) counts
   no installation-wide rule of the roles of the grant (audit, connections,
   providers, approval evidence), only folder rules that `decide` then
   confines to the folder. A handler that reads a realm role of the token
   directly does so only on an object the caller passed `decide` for (the
   technical details of a run) or for a step that opens no right by itself
   (activating break-glass, which counts for nothing in the folder and
   `decide` refuses outside); the administrator listing and the counts
   exclude a check identity by name. A deputy never acts in the folder.
   Further grants are written by `grant_check` and ended by `revoke_check`
   of the access store (one chain entry and one `role_changed` row each);
   the grant of `/flow-check` is part of the migration, like the folder,
   and has no chain entry. A check person gets no binding of its own; a
   binding that names its group counts for nothing.
5. **Hidden everywhere.** The library leaves the folder and its workflows
   out for everybody, its check persons included; find, the service
   account overview of the start page, the inventory `papaia.inventory/1`
   and the run statistics of `flow-control` (states, waiting for review,
   durations, trigger delays, created runs) do the same. Approval tasks of
   its runs appear only in the task list of a principal with the check
   grant. The console drops the folder from every library view besides.
6. **Listed on request.** `GET /api/v1/library?include_check=true` lists
   the folder and its workflows (metadata only, each item with `check`) for
   `flow-admin` who is neither a deputy nor a check identity; anybody else
   gets `FLOW-ACCESS-NO-ROLE`. The listing opens no other right in the
   folder.
7. **Counts.** `GET /api/v1/inventory/counts` answers `persons` (active
   persons of the directory without a check grant), `workflows` (outside the
   check folder) and `connections` (by the folder of their newest version,
   outside the check folder), for `flow-admin` and the check persons; a
   smoke reads it before and after.
8. **Audit stays whole.** Hiding is no access control and leaves no entry
   out. The guard marks a request that acts in the check folder; every
   entry of the governance chain written for it carries `folder_kind:
   check` in its detail. The row of `papaia.audit/1` has no field for it
   and stays as for every other folder. The mark is set by the request
   guard: a write outside a request (engine, worker, scheduler, for example
   for a run in the check folder) writes its entry as for every folder but
   without `folder_kind`; it is told apart by the folder or workflow it
   names.

## Consequences

- A smoke can run any number of times and change none of the counts of
  FLO-20-A3; its objects stay as evidence with the retention of every other
  object.
- An installation that already has a folder `/pruefordner` cannot apply the
  migration; the folder has to be renamed first (no released version has
  one).
- The check persons of the smoke must have nothing to do outside the
  folder; an operator who gets the check grant loses every other right
  until it is revoked.

## Alternatives considered

- **Delete the objects after the smoke.** Rejected: needs a delete path for
  workflows, runs and chain entries that the audit chain and the retention
  rules exclude.
- **A flag per workflow instead of a folder.** Rejected: the rights model
  decides by folder; a flag would need a second rule set beside it.
- **A binding role for the check persons.** Rejected: a binding reaches the
  folders below it and the root's owners would reach the check folder.
- **A binding of the group `/flow-check` on the check folder.** Rejected:
  no binding names the check folder, so that neither an administrator nor a
  restore can widen the rights in it; the group holds the check grant
  instead.

## Addendum (2026-11-24): the data owner of the check folder

The example workflow of the smoke (FLO-20-A1: webhook, step, approval by a
second person, completion) has a webhook trigger and so the risk level H:
its version needs the slots `reviewer` and `data_owner`. `data_owner` is
filled only by a designated person who is not an author and decided no
other slot (`approval.refusal`); point 3 kept every designation out of the
check folder, so with two check persons the slot stayed open and the
example never became active.

1. **A third check person.** The smoke acts as three check identities: A
   submits, runs and activates, B takes the reviewer slot and decides the
   approval step of the run, C takes the data owner slot. With the bundled
   provider they are `flow-check-1`, `flow-check-2` and `flow-check-3`;
   with an external issuer `FLOW_CHECK_ACCOUNTS` names exactly three
   accounts, the third being C (`check_identity.owner_of`).
2. **The one designation of the check folder.** C holds the designation
   `data_owner` of the check folder and of nothing else. flow-api decides
   it from the verified token on every request (`AccessStore.is_check_owner`:
   the configured name of C, from the token or, where it carries none, from
   the directory by the person's id, and, with the bundled provider, the person the
   reconciliation lists under that name in `flow_directory.check_persons`;
   with an external issuer the third check account) and marks the decision
   of the data owner slot of a version in the check folder; flow-control
   takes the mark for that slot of the check folder only and never for a
   deputy (`Releases.decide`). No row of `flow_access.designations` names
   the check folder: the store and the database still refuse one, so no
   administrator and no restore can add another designation there, and the
   external issuer, which has no directory reconciliation, is served the
   same way. Every rule of separation of duties stays: C is no author of
   the version and decides no second slot of it; A and B never take the
   slot (`FLOW-ACCESS-OWN-WORK`, `FLOW-RELEASE-NOT-DESIGNATED`).
3. **Activation in the check folder.** An author activates a version of
   level G only (`Reach.STAGE_G`); level T and up needs `flow-operator`.
   The check grant gives no operator role; in the check folder it reaches
   the activation of an approved version of any level instead, and nowhere
   else. The approval of the version is unchanged: activation needs every
   slot approved.

The smoke itself (`flowctl smoke`) and its helper in flow-api act through
the console sessions of the three check persons; see the manual of the
standalone delivery, section "Rauchtest".
