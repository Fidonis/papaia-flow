---
adr: 0107
title: A wait deadline fails the step (spec change 36)
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - run-model
  - compensation
  - approvals
supersedes: null
superseded_by: null
---

# ADR 0107: A wait deadline fails the step (spec change 36)

## Context

Until now, when the deadline of an approval (`due`) or a signal (`timeout`
of `wait_signal@1`) passed, the run ended as `timed_out` (ADR 0026,
ADR 0077). Part 1.3 compensates only `failed` and `cancelled`. A run that
timed out while waiting therefore kept its effects: in A2 the HR record, the
account and the badge stayed. `try` and `on_error` could not handle a
missing answer, so a workflow could not escalate to a deputy either.

## Decision

1. **The deadline fails the step.** When the deadline of an approval, a
   review of `validate@1` or a `wait_signal@1` passes, flow-control fails
   the waiting step with error `{"class": "timeout", "detail": ...}`.
2. **Handling as for any failed step.** Inside `try`, or with
   `on_error: continue`, the run goes on and the walk sees the error as
   `steps.<id>.error` (ADR 0029). Otherwise the run ends `failed`, and the
   steps with `compensate` that succeeded are compensated in reverse order
   (AR-17).
3. **New model edge `waiting → failed`.** It is added to the state model
   (`papaia_flow_model.states`), to the model event `wait_timeout` that the
   property test explores, and to `flow_exec.transitions`
   (migration `0011_wait_deadline_fails.sql`).
4. **`timed_out` stays for the run deadline.** The `timeout` of the
   workflow (run deadline, AR-16) still ends the run as `timed_out` without
   compensation, as part 1.3 says.
5. **Late answers.** A decision or signal that arrives after the deadline
   finds no waiting step and changes nothing, as before (ADR 0077).
6. **A2.** The contract wait now has `timeout: 30d`. Without a signed
   contract the onboarding is undone; the regression file has the case.

## Consequences

- Workflows that relied on `timed_out` for an unanswered approval now see
  `failed`. Dashboards and alerts that count `timed_out` count only run
  deadlines from now on.
- An approval with `due` inside `try` can escalate in `catch` (A4, A6).
- Spec change 36 is decided; the specification text (part 1.3, AR-16,
  AR-17) has to follow.

## Verification

- `packages/flow-engine/tests/test_execution.py::test_wait_deadline_and_run_timeout` (DB).
- `packages/flow-engine/tests/test_execution.py::test_an_expired_wait_compensates_the_steps_before` (DB).
- `packages/flow-engine/tests/test_planning.py::test_an_expired_wait_comes_back_to_the_planner_inside_try` (DB).
- `packages/flow-interpreter/tests/test_runtime.py::test_an_unanswered_approval_goes_to_catch` (DB).
- `packages/flow-interpreter/tests/test_runtime.py::test_an_unanswered_approval_compensates_what_ran_before` (DB).
- `packages/flow-model/tests/test_states.py`, property test with `wait_timeout`.
- A2 regression case "no signed contract before the deadline".
