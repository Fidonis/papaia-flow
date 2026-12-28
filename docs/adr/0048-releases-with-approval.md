---
adr: 0048
title: Releases with approval, risk levels and change classes
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - governance
supersedes: null
superseded_by: null
---

> Amended by ADR 0205 on 2026-12-16: the separation of duties of a release
> (no author, one person per release) holds while the platform setting
> `approvals.four_eyes` is on; while it is off an author may decide any slot
> the designation allows and one person may fill several slots, flagged
> `selbstfreigabe`.

## Context

M2 WP5 replaces the interim rule of ADR 0043 (only the administrator
activates directly) with releases that are approved per risk level. The
requirements are SE-11 (the closed digest is approved together with the
capability diff), SE-12 (separation of duties on `person_id`, the CI identity
never approves), SE-13 (levels G, T, H, K), SE-14 (author ceiling), SE-56
(change classes), SE-57 (approval evidence), FA-20 and AR-37. Part 3.3 lists
who approves (`flow-reviewer`, never own work) and who activates triggers
(operator, administrator, the author only for level G).

## Decision

1. **Release.** A release is a submitted definition with its deployment
   digest, behaviour digest, lock file, capability list, capability diff
   against the active deployment, risk level with reasons, approval slots,
   change class, author ceiling, submitter and authors. It lives in
   `flow_api.releases`; flow-control writes it, flow-api reads it.
   States: `submitted`, `approved`, `rejected`, `active`, `superseded`.
2. **Risk level** (`papaia_flow_release.risk`). G only when every condition
   holds (private folder, `caller`, only manual triggers, only reading
   effects, class at most `internal`, no `notify`); any trigger of T, H or K
   raises the level; a definition that triggers nothing but misses a
   condition of G is T. Unknown data classes are K. Webhook and mail
   triggers are recognised by the trigger type name; schedule triggers by the
   provider `schedule`. "Decision about persons", SE-18 d, code steps and the
   autonomous step type have no marker in the definition yet; they follow
   with M4.
3. **Private folder.** The bindings that reach the folder, apart from those
   on `/`, name exactly one person. Bindings on `/` are the administration
   of the installation and would otherwise make every folder shared.
4. **Slots.** G: self approval by the editor who activates (`self`). T:
   `reviewer`. H: `reviewer` and `data_owner`. K: additionally `dpo`. The
   works council "by agreement" is not a slot until a customer agrees one.
5. **Who fills a slot.** Every slot needs the realm role `flow-reviewer`
   with a `reviewer` binding on the folder (3.3: only reviewers approve).
   `data_owner` and `dpo` also need a designation
   (`flow_access.designations`, managed with `manage_bindings`; `dpo` only
   on `/`). Each slot is filled by a distinct person who is neither the
   submitter nor an author in the diff; authors are the submitter and every
   person who saved a draft since the last activation. Any rejection ends
   the release.
6. **Author ceiling.** Every connection of the lock file outside the
   submitter's rights of use is listed in `author_ceiling` and raises the
   level to at least H. Rights of use arrive with connections (WP8); until
   then every connection is beyond the ceiling.
7. **Change class.** `cosmetic` when behaviour digest (AR-66), lock file and
   capability list equal those of the active deployment; it is adopted by a
   person with `edit_draft` without a new approval, with an evidence row
   `adopt` and a chain entry (SE-56 a). Every other change is `behaviour` or
   `new` and needs the slots of its newly computed level, also with an empty
   capability diff (SE-56 b, c). The active version keeps running until a
   new release is activated (T-65).
8. **Activation paths.** `POST /workflows` (state active) is the editor's
   path: an approved release of exactly this deployment digest (also needs
   `set_trigger` at the release's level), adoption of a cosmetic change, or
   self approval of level G (`set_trigger` with reach G). Operators and
   administrators activate an approved release with
   `POST /releases/{id}/activate` (`set_trigger`). flow-control computes the
   level, class and digests again and refuses anything that is not approved
   (`FLOW-RELEASE-APPROVAL-REQUIRED`); it takes none of them from flow-api.
   Deployment and release move in one transaction.
9. **CI identity.** `flow-deployer` submits drafts; its submissions of a
   release are refused from level T on (`FLOW-RELEASE-UNSIGNED-SUBMISSION`,
   SE-12 a) because no signed commits name the authors yet. It never
   approves, adopts or activates.
10. **Approval evidence.** One immutable row per decision in
    `flow_gov.approval_evidence` (who, when, deployment digest, parameter
    hash, decision, business key `release/<workflow>/<id>`, level; no
    content), kept apart from run data. UPDATE, DELETE and TRUNCATE are
    refused by triggers. Readable by auditors (`view_approval_evidence`, a
    row added to the matrix) and by the designated data owner of the folder;
    not by the administrator (SE-57 names only these two). Search by business
    key; the JSON answer is the export for a DMS.
11. **Express path** (SE-56 d). A submission with `express` is allowed at
    level H only (T and G need one reviewer anyway, K never). The reviewer
    alone approves; the release can be activated at once and gets
    `review_due` five working days later (P-23, Monday to Friday without
    the public holidays of the installation: `FLOW_HOLIDAYS` of
    flow-control, ISO dates separated by commas, default empty; an invalid
    entry stops flow-control at start). The designated data owner then approves or
    rejects; a rejection blocks the release and switches the kill switch of
    the workflow on. flow-control blocks every express release whose review
    is overdue in its housekeeping round, with a chain entry
    `release.blocked`; a blocked release can no longer be activated.
12. **Error codes.** `FLOW-RELEASE-*` in German and English; a decision on
    one's own work uses `FLOW-ACCESS-OWN-WORK`.

## Consequences

* The dev demos submit, have Rita (reviewer) and Dora (data owner, a new
  synthetic user) approve, and then apply.
* Not yet covered: overlays and bundles of other installations (SE-12 c, WP7);
  pausing a step with `unapproved` when a capability hash changes under an
  active release (SE-11, T-40; detection exists since M1); retrying across
  an approval step (T-28, approval steps in M4); pseudonymising evidence
  after the retention duty (P-21); rights of use for tools and service
  identities in the author ceiling (WP8).
