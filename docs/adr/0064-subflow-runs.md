---
adr: 0064
title: Subflow runs pinned by deployment digest
status: Accepted
date: 2026-11-17
deciders:
  - WilhelmSebastian
tags:
  - runtime
  - release
supersedes: null
superseded_by: null
---

# ADR 0064: Subflow runs

## Context

`subflow` is part of the definition format (AR-11) and of the lock file
(AR-42, FA-22: only by digest; a channel is resolved at submission). In M1
the interpreter refused it at load (ADR 0030). T-28: a changed child needs a
new decision.

## Decision

1. **Two plan steps.** The planner splits `subflow` at path `p`:
   * `p/start` (`at_most_once`) carries the pinned deployment digest and
     the rendered `input`;
   * `p` waits for the signal `subflow.done` with the child run as
     correlation.
   The output of the step is the output of the child run. A child that
   does not end in `succeeded` fails the step (`subflow_failed`), so `try`
   and `on_error` work as for any step. A step whose channel is not resolved
   in the lock file fails with `subflow_unresolved`.
2. **flow-control starts the child.** A claimed `p/start` is never handed
   to a worker: flow-control checks it after the kill switches and executes
   it itself.
   * The digest must be an active deployment of this environment.
     Otherwise the step fails with `unapproved`, and the parent needs a new
     release (T-28).
   * The child runs in `service` mode under its own identity; a child in
     `caller` mode is refused (`subflow_mode`).
   * Parent and child have the same data class (`subflow_data_class`), so
     no data crosses classes in either direction.
   * A row in `flow_api.subflows` is written before the child starts. A
     repeated start returns the same child. A start whose child is unknown
     after a crash is an unknown outcome and goes to review, never to a
     second child.
3. **Delivery.** Each round of the control loop hands the end of finished
   children to their waiting parents (`outcome`, `output`), once per child.
   A child that ends before its parent waits is handed over in a later
   round.
4. **A parent takes its children along.** A parent that ends while its child
   still runs (cancelled or timed out) gets its child cancelled by
   flow-control in the next round, with actor `flow-control` and the reason
   in the run audit, and an entry `run.subflow_cancelled` in the governance
   chain. A child of a child follows one round later.
5. **Not in M2.** Children in `caller` mode, and children of another data
   class, are refused rather than supported.

## Consequences

* The trigger of the child is the event `subflow` with `data` = input and
  `parent` = run and step. The run list shows the child as its own run.
* Start, refusals, delivery and the cancellation of children are tested
  against the database (`test_subflows.py`); the claim path in
  `control_api` (the start never reaches a worker) in
  `test_worker_protocol.py::test_subflow_start_is_executed_by_flow_control_not_handed_out`.
