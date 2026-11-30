---
adr: 0028
title: A call that could not be aborted under a kill switch goes to review
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - engine
  - model
supersedes: null
superseded_by: null
---

## Context

P-10 and T-11 require: with the kill switch on, new steps do not start,
running steps get the abort signal, and a step that cannot be aborted and may
have an external effect runs to its end, after which the run goes to
`needs_review`. The model of ADR 0026 and the execution layer of ADR 0027
deferred every report of a paused run until the switch was released; the run
then continued as if nothing had happened. Part 1.3 has no edge
`paused → needs_review`.

## Decision

- A worker may report while its run is paused. The report is taken at once:
  - `not_sent`: nothing was sent; the attempt does not count, the step is
    pending again.
  - any other result of an `at_most_once` step: the step becomes `unclear` and
    the run moves `paused → needs_review` with cause `kill_switch`.
  - any other result of a `safe` or `idempotent` step: the step is pending
    again and is repeated after the switch is released.
- The run keeps no lease after such a report.
- The edge `paused → needs_review` is added to the model, the transition table
  and the state test (spec change 17). The conformance test replays it.
- An operator decision on such a run follows AR-48 as for every other unclear
  step; if the switch is still on, the next step still does not start.

## Consequences

- An aborted call of a step with possible effect is reviewed before the run
  continues, even if the worker reports an error: the call may have reached
  the target.
- `needs_reauth` still defers the report (OP-92); only the kill switch takes it.

## Decision record

The client accepted the edge `paused → needs_review` (spec change 17) on
2026-11-16.
