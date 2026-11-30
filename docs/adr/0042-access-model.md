---
adr: 0042
title: Access model — reading of the rights matrix, folder roles and reach
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - rbac
supersedes: null
superseded_by: null
---

## Context

Part 3.3 fixes the realm roles, the folder roles, the objects and a matrix
of actions per realm role. It states that "a right only arises from realm
role (capability) and folder binding (reach)". The matrix does not say which
folder role a binding must have for each cell, and some cells read "all",
"folder", "own" or carry a condition. SE-10 needs every cell tested, so the
reading must be fixed before the first test. The client asked to decide such
points the safe way.

## Decision

1. **Library.** The model is a pure library `packages/flow-access` without
   I/O (3.3: "library on PostgreSQL"; the store follows in its own package
   part). The matrix is data (`MATRIX`); the test file holds an independent
   transcription of 3.3 and compares both.
2. **Folder roles include each other only along one line:**
   `owner ⊃ editor ⊃ runner ⊃ viewer`. `reviewer` and `support` include
   only `viewer`. An owner is therefore no reviewer and no support person;
   these duties are bound on their own.
3. **Reach per cell.** "ja" and "Ordner" need a binding on the folder of the
   object or above it, in the environment of the object:
   * `flow-user`, `flow-author`, `flow-reviewer`, `flow-operator`: `viewer`
     to see, `runner` to start, cancel (operator), retry or switch triggers,
     `editor` to change drafts, use connections, set triggers of level G and
     kill own workflows, `reviewer` to approve and confirm.
   * `flow-admin`: `owner` for every folder-bound action. A binding at `/`
     gives an administrator the whole installation; without it the realm role
     grants nothing in folders.
   * "alle" (auditor and admin on run metadata, auditor on workflows, audit)
     and installation objects (connections, provider registration) are
     installation wide; they are no folder objects.
4. **"eigene"** means the run was started by the same `person_id` (never the
   token `sub`, SE-12 b), and the person still needs a binding (`viewer` to
   cancel, `runner` to retry).
5. **"nicht eigenes" (approve release, confirm promotion, confirm use of a
   connection, approve a provider registration):** denied when the person is
   among the authors or the submitter of the work (`own_work`), for every
   realm role, also for `flow-admin` (SE-12 d).
6. **Folder role `support` (SE-55)** gives payload views of `service` and
   `owner` runs only together with the realm role `flow-user`, `flow-author`
   or `flow-reviewer`. `flow-operator`, `flow-auditor` and `flow-admin` stay
   without payloads even with a `support` binding (their "must not" in 3.3).
   The decision carries the obligations `justification` and `time_limited`.
7. **`flow-deployer`** counts only on service identities and only for
   `edit_draft` (submit). A person token with this role gets nothing from it.
8. **`flow-breakglass`** grants nothing without an activation in Flow
   (SE-27). An active activation gives installation-wide cancel, trigger
   pause, kill switch and run metadata; payloads only after confirmation by
   a second person. Approving, editing and administration are never part of
   break-glass.
9. **Several realm roles** give the widest allowed view (an unredacted view
   before a redacted one).
10. **Shared folder.** A folder is shared when its bindings name a group or
    more than one subject; it then needs two `owner` bindings of distinct
    persons, counted per environment. A group as owner does not count.
11. **Bindings** are added for `flow-admin` with `owner` reach
    (`manage_bindings`); 3.3 lists bindings among the admin duties.
12. **Review of uncertain effects.** Deciding a run in `needs_review`
    (AR-48) is an operator duty that 3.3 does not list; it is the action
    `resolve_review` for `flow-operator` (`runner` reach) and `flow-admin`
    (`owner` reach).
13. **Reason codes.** Denials carry a reason code only; each has an error
    code `FLOW-ACCESS-*` or `FLOW-STEP-*` with a text in German and English
    that names no object (SE-16).

## Consequences

* Administrators need a binding. A fresh installation gets one bootstrap
  binding of the first administrator at `/` in each environment; this is
  part of the store (WP2) and recorded in the governance chain.
* Every API operation names one `Action`; an operation without an action
  is a test failure (WP3, WP4).
* The reading is narrower than a literal "ja" in places (admin needs a
  binding, owner is no reviewer). It can be widened by a later ADR; it is
  never widened silently.
