---
adr: 0029
title: Runs planned step by step, operator audit
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - engine
  - interpreter
  - operations
supersedes: null
superseded_by: null
---

## Context

The execution layer of ADR 0027 runs a fixed list of steps. Definitions have
control flow (`switch`, `for`, `repeat`, `try`, `parallel`) whose path depends
on step outputs, so the steps of a run are not known at its start (WP5).
AR-48 needs every operator decision recorded with actor and reason (WP6).

## Decision

- **Planned runs.** `start(RunStart)` creates a run with an empty plan; the
  execution layer asks a `Planner` for the next steps (`Extend`) or the end of
  the run (`Complete(succeeded | failed, output)`) whenever the planned steps
  are done, in the same transaction. The planner gets the run input, the
  start time and every planned step with status, output and error.
- The planner is deterministic and has no side effects; it re-derives the
  position in the definition from the recorded steps (replay). Step ids are
  unique paths that include the iteration (`each[2]/send`).
- Planned steps are immutable: the database accepts only an extension at the
  end of `runs.steps` (`FX003` otherwise).
- `StepPlan` carries the step type and its rendered configuration, the
  declared idempotency key, retry backoff and `on_failure`. With
  `on_failure: continue` a failed step is recorded with its error class and
  the planner decides (`try`, `on_error: continue`); otherwise the run fails
  and compensates (AR-17).
- Signals carry an output. `deliver_signal(name, correlation, payload)` wakes
  exactly the runs whose current step waits for that signal with that
  correlation key (FA-35).
- Workflow concurrency (FA-04): a run with a concurrency key is rejected,
  cancels the oldest run of the key, or waits unadmitted in the queue until a
  run of the key ends.
- **Audit.** Review decisions need an actor and a reason; operator abort and
  kill switch changes are audited when an actor is given. The table
  `flow_exec.audit` is append-only (`FX005`).
- **Review rate.** `metrics()` reports runs and reviews per workflow over 24 h
  and alerts above 1 % from 5 reviews on (GW-68).

## Consequences

- The review rate is per workflow; the split per provider needs the provider
  of the reviewed step in the journal (open, WP7).
- Compensation steps are executed by the interpreter's compensator, without an
  attempt mark of their own; that is closed with the worker protocol (WP8).

## Decision record

The client asked for the review rate per provider in WP7 (spec change 20).
It is implemented without the journal: `step_states.reviewed` (engine
migration 0003) marks a step that went to `needs_review` and survives the
operator decision. `Metrics.provider_review_rates` counts, per provider, the
runs of the last 24 h that attempted one of its steps and the runs with a
reviewed step of it; the alert is `review_rate_provider:<name>` (GW-68).
