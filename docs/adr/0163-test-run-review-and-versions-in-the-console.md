---
adr: 0163
title: Test run, review and versions in the console
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - console
  - releases
supersedes: []
superseded_by: null
---

# ADR 0163: Test run, review and versions in the console

> Test run, review, activation and versions of a workflow in the console
> (FL-05, FL-06; FLO-06, FLO-07 after Ä-54; PLT-59). Builds on ADR 0048
> (releases with approval), ADR 0114 (versions), ADR 0117 (dry runs of the
> API) and ADR 0151 (four eyes).

## Context

An author tries a workflow before it is active, a second person reviews the
change in plain words, the author activates it, and an earlier version can
come back. The API already had releases, decisions, activation and the list
of versions; the console had none of them, a rejection carried no reason, a
version could only be rolled back without a review, and the dry run of
ADR 0117 needs a result for every step from the caller.

## Decision

1. **Test run** (`POST /api/v1/workflows/test-run` with a definition,
   `POST /api/v1/workflows/{name}/test-run` for the stored one; right
   `edit_draft` on every folder the workflow lived in). The planner decides as
   in a run; nothing is called. A step that writes, sends or deletes (the
   declared effect of its capability, the same rule as the run view;
   undeclared counts as writing) is `would_send` with its rendered input. A
   reading step takes the sample output of the request, else the walk stops
   (`no_sample`). Approvals end as the author chose (`approved` takes the
   first outcome of the step, `rejected` the last). A step the planner cannot
   plan is `failed` with `FLOW-STEP-FAILED` and its error class only; the
   steps after it in document order are `not_reached`. The answer carries
   `mode: test`. A test run is no run: it is not in the run list and never
   counts for a version. flow-control writes the chain entry
   `workflow.test_run` with `mode: test`, outcome and number of steps, never
   a value. Input at most 64 KiB, at most 200 samples and 256 KiB; unknown
   fields are refused.
2. **Review.** `GET /api/v1/releases/{id}` adds `review.changes` (kinds such
   as `step_added`, `step_moved` with positions, `data_class_changed`, named
   by the step's `title` or id), `review.compare` (line compare with `=`, `-`,
   `+`, at most 4000 lines) against the version active before, and
   `self_review`: the caller authored the version and four eyes hold
   (display only; flow-control refuses with `FLOW-REVIEW-SELF`, 403). The
   console page `/tasks/releases/{id}` (the link of the task) shows the
   status line, the changes, the compare, "Freigeben" and "Ablehnen" or the
   fixed text of `FLOW-REVIEW-SELF`, and "Jetzt aktivieren" for a reviewed
   version.
3. **Reason of a rejection.** `POST /releases/{id}/decision` takes `reason`
   (at most 1000 characters); a rejection without one is refused with
   `FLOW-API-INVALID-REQUEST`. It is stored with the decision (migration
   `0035_release_decision_reason.sql`) and shown to the author; the chain
   records `reason_given`, never the text.
4. **Versions.** `GET /api/v1/workflows/{name}/versions/{version}` returns
   the definition of a version (no time limit). `POST
   .../versions/{version}/restore` submits that definition as a new release
   (default change note `restored from version <n>`); it needs a review like
   every change and the active version stays active. The console page
   `/workflows/{name}/versions` lists, compares two versions and restores.
5. **Confirmation of writing actions** (PLT-59): every writing action of
   these pages is classed in `apps/console/src/writingActions.json`
   (`reversible`, `final`, `others`). Approve, reject, activate and restore
   affect others: the dialog names the workflow and, for a decision, the
   submitting person. The focus starts on "Abbrechen"; Escape and a click
   beside the dialog cancel without a change.

## Consequences

- A restored definition keeps the version number it had (ADR 0114: a digest
  keeps its version), so restoring version 1.0 makes 1.0 active again
  instead of a new number. FLO-07-A3 asks for a new number; this needs a
  change of ADR 0114 and is open. The confirmation sentence says "als neuer
  Entwurf" without a number for that reason. (Done by ADR 0170: a restore
  reserves a new number and the confirmation names it.)
- Reading steps of a test run do not call their targets yet: the silent
  token of FL-15 for the person is not proven (EF-01). Until then the author
  gives sample outputs; without one the test run stops at the step.
- Built-in control steps (`set`, `switch`, `transform`) are not listed in the
  test run; their values are part of the next step's input.
- The page titles of the new pages stay those of their sections (`/tasks`,
  `/workflows`) until the page list names them.

## Addendum (FLOW-092): submitting from the console

- The plan answer (`POST /api/v1/workflows/plan`) gets the block
  `submission` (`papaia_flow_services.submission_preview`). It calls the
  same `prepare` as `POST /api/v1/releases` and the same checks in the same
  order (pending release, data class of the role, selectable service
  account, deputy, second person), so the console shows what a submission
  would be without a second rule set. It only reads: no release, deputy,
  chain entry, audit row or command to flow-control.
- `reason` is one code of a closed list. Beside the six codes of the ticket
  it has `review_not_needed` (level G or a cosmetic change without a second
  person, which flow-control refuses with `FLOW-RELEASE-NOT-NEEDED`) and,
  for library rows only, `no_draft`. A code names the check, never a
  person, folder or value.
- Without `edit_draft` in every folder of the workflow the block holds only
  `no_edit_right`; without sight of the active version it holds no compare.
- Library rows carry `may_submit` and `reason`; submitting stays
  `POST /api/v1/releases`.
- A level-G change under four eyes is still self-activated by flow-control
  (unchanged); the console shows the slot "self" only while four eyes are
  off.
