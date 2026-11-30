---
adr: 0094
title: The review of a checked pass names who decides
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - approval
  - validation
supersedes: null
superseded_by: null
---

# ADR 0094: The review of a checked pass names who decides

## Context

`validate@1` with `on_reject: approval` (AR-67) sends a rejected value to a
person. Writing the templates of ADR 0093 showed that this path could not
be decided in a real run:

- The planner planned the review without assignees or outcomes.
  flow-control opens a task only when outcomes are set, so no task came
  into being.
- The planner read `output.outcome == "approve"`. flow-control delivers
  `{decision, form, decided_by}` (ADR 0077).
- The replay hid both, because the X1 regression scripted the field the
  planner read.

A second gap: `then: reject` in an escalation ends the task with `reject`
or `rejected`. With other outcomes the run saw a decision the step did not
declare.

## Decision

- `validate@1` gets `review: {assignees, due, escalation}`.
  - `on_reject: approval` requires it (`FLOW-VALIDATE-REVIEW-MISSING`).
  - The review is an approval with the outcomes `approve` and `reject`.
  - `due` and `escalation` follow ADR 0077.
- The planner reads `decision`. `approve` lets the run go on with
  `{valid: false, approved: true, value}`; anything else fails the step
  with `invalid_input`.
- An approval whose escalation has `then: reject` must list `reject` or
  `rejected` among its outcomes (`FLOW-APPROVAL-REJECT-OUTCOME`).
- The scripted outputs of the templates must fit the shipped providers.
  Every field must be one the action declares, so a template cannot read
  a field the provider never returns (X1 read `rowcount`; the `sql`
  provider returns `row_count`).

## Consequences

- The X1 example in part 1.7 names no reviewer and is not valid as
  written. The template and the fixture add `review` with the role
  `maintenance-lead`.
- Templates and fixtures read `steps.<approval>.output.decision`.

## Verification

- `packages/flow-services/tests/test_approvals.py::test_a_rejected_checked_pass_is_decided_by_its_review`
  (DB): task with assignees and outcomes, approve goes on, reject fails.
- `packages/flow-interpreter/tests/test_planner.py::test_validate_with_approval_on_reject`.
- `packages/flow-definition/tests/test_validator.py::test_a_review_names_who_decides_and_a_rejecting_escalation_has_a_reject_outcome`.
- `packages/flow-services/tests/test_template_outputs.py`.
