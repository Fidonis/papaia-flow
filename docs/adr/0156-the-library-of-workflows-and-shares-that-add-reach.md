---
adr: 0156
title: The library of workflows and shares that add reach
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - console
  - rbac
  - security
supersedes: null
superseded_by: null
---

# ADR 0156: The library of workflows and shares that add reach

> Builds on ADR 0042 (access model), ADR 0114 (clone) and ADR 0148 (kit frame).

## Context

FL-03 asks for a library of workflows (`/workflows`: folders on the left, a
table with title, status, trigger, last run, owner and folder; search over
title and description; filters status and trigger) and for sharing: a
person or a group gets "Ausführen", "Bearbeiten" or "Prüfen" on a workflow,
optionally until a date. Nobody may grant a right they do not hold
(FLO-03-A3). Duplicating gives a draft without active triggers, moving takes
the rights of the target folder, archiving ends the starts (FLO-03-A5).

Rights so far arise only from a realm role and a folder binding (ADR 0042).
Bindings are an administrator duty (`manage_bindings`) with owner rules per
folder (two owners for a shared folder), so they cannot serve as the
everyday "share with Cem" of an author.

## Decision

1. **Shares are their own record.** `flow_access.shares` (migration
   `0014_shares.sql`) names either one workflow or one folder (and every
   folder below it), a person or an IdP group, a level `run`, `edit` or
   `review`, an environment and an optional end `until`. A service identity
   is never the subject of a share. Revoked shares stay as history.
2. **A share adds reach, never a role, and only for its level.** In the
   decision (`papaia_flow_access.matrix`) an active share counts like a
   binding with the folder role of its level (`run` = `runner`, `edit` =
   `editor`, `review` = `reviewer`), on its folder or on the target of its
   workflow, but only for the actions the level stands for
   (`SHARE_GRANTS`), and only within the reach the share demands on top of
   the rule of the realm role:
   - `run` ("Ausführen"): see and start the workflow; cancel, retry and see
     the metadata and payload of the holder's own runs.
   - `edit` ("Bearbeiten"): `run`, plus saving drafts, the run metadata of
     the workflow, triggers in stage G, the kill switch of the holder's own
     work and connections the holder may use (the reach of `flow-author`).
   - `review` ("Prüfen"): see the workflow and approve its release.
   The realm role still decides the capability: a `run` share lets a
   `flow-user` see and start the workflow, never edit it. Duties that come
   with a binding of the same folder role (promotion, triggers outside
   stage G, the kill switch, review of runs in `needs_review`, other
   people's runs, confirming a promotion or the use of a connection) stay
   with bindings, which only administrators give (`manage_bindings`). So an
   author who shares `run` with an operator passes on no operator duty the
   author lacks (FLO-03-A3, least privilege). A share never gives `owner`,
   so no share changes bindings or the owner rules of a folder.
3. **The workflow travels with the target.** `Target.workflow` carries the
   name where the API knows it (library, listing, reading, versions, start,
   signal, saving a draft, runs). Where it is empty, only folder rights
   count; that is the narrower reading. A share of the workflow counts for
   saving a draft only while `metadata.folder` stays the workflow's current
   folder (that of the newest version or of the active one). A draft that
   names any other folder is a move: it needs the caller's own
   `edit_draft` in that folder and in every folder the workflow lived in,
   the rule of point 8, checked by the same function
   (`FlowApi.require_draft_rights`) for `POST /workflows` and
   `POST /workflows/{name}/move`. So a share of a workflow never opens
   another folder, on either path.
4. **Who shares.** Sharing needs `edit_draft` on the object (`flow-author`
   with `editor` reach, `flow-admin` with `owner` reach) and the level being
   granted held on the same object by a binding or an active share. A level
   held only until a date is passed on until that date at most. Otherwise
   403 `FLOW-ACCESS-SHARE-BEYOND-OWN` ("Sie können kein Recht vergeben, das
   Sie selbst nicht haben."). An end in the past is 403
   `FLOW-ACCESS-SHARE-UNTIL-PAST`. A deputy never shares. Revoking needs
   `edit_draft` on the object. Revoking a grantor's right does not revoke
   the shares the grantor gave; they are listed with the object
   (`GET /shares`) and revoked there.
5. **Read on every request.** The store loads the shares of the caller with
   the bindings on every request (KE-12); groups follow the directory as for
   bindings. An ended share grants nothing from the instant of its end. A
   person whose ended share covers the object gets 403
   `FLOW-ACCESS-SHARE-EXPIRED` instead of "not found": they knew the object
   through the share, so the answer reveals nothing new (FLO-03-A4); everyone
   else still gets `FLOW-API-NOT-FOUND` (SE-16). For an ended share of a
   folder this holds for every object in the folder and below, including
   workflows saved after the end: the former holder learns that some object
   of that name exists in a folder they once could see. This is accepted:
   the folder and its naming were known through the share, the answer names
   no content, and telling objects apart by the time of their first
   deployment would need the deployment history in every denial.
6. **Audit.** Every created and revoked share is one governance entry
   (`share.created`, `share.revoked` with object, subject kind, subject,
   level, environment, end) and so one `papaia.audit/1` row `role_changed`
   with the correlation id of the request.
7. **Library.** `GET /library` lists the newest deployment of every
   workflow the caller may see, with the status label (draft, waiting for
   review, reviewed but not active, active, rejected, archived), the trigger
   types, the last run (only when the caller may see that run's metadata),
   the owner (who saved the first deployment) and the folder. Query fields
   are checked; unknown fields are refused.
8. **Duplicate, move, archive.** Duplicating is the clone of ADR 0114 (a
   draft, no subscription). Archiving is the retirement (no active
   deployment, no further start). Moving (`POST /workflows/{name}/move`) saves
   the newest definition with the new `metadata.folder` as a draft; it needs
   the caller's own `edit_draft` in the target folder and in every folder the
   workflow lived in, from bindings or folder shares; a share of the
   workflow does not count there, so a holder of an `edit` share never moves
   the workflow out of the owner's folder, neither by this endpoint nor by
   saving a draft with another `metadata.folder` (point 3). A workflow that
   was never active is in the new folder
   at once; an active one keeps running in the old folder until the moved
   version is released, because a change of who may start it is a change
   under four eyes like any other. Shares of the workflow stay.
9. **Console.** The console shows the library on `/workflows` (navigation
   group "Bauen") with the share dialog of FL-03. The page only shows what
   the API answers; writes carry the session's synchronizer token.

## Consequences

- A share is narrower than a binding by construction (no owner, no service
  identity, one environment); the owner rules of ADR 0042 stay untouched.
- `Target` has one more field; decisions without a workflow name behave as
  before.
- Open: a share whose grantor lost the right stays until it is revoked; a
  report of such shares belongs to the recertification (SE-37). Export and
  import of a workflow file (FLO-15, SOLL) follow with their own ticket.
- The library shows the folders as a tree with display names and offers
  moving and copying in each row's menu; a target folder must exist. See
  ADR 0210.
