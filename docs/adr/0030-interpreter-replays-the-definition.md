---
adr: 0030
title: The interpreter replays the definition over the recorded steps
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - interpreter
supersedes: null
superseded_by: null
---

## Context

WP5 runs `flow.papaia/v1beta1` definitions on the execution layer. ADR 0029
lets a planner extend a run step by step. The interpreter needs to know where a
run stands in the definition after a restart of `flow-control`, without a
second state store next to the run.

## Decision

- Package `packages/flow-interpreter` (`papaia_flow_interpreter`). The
  `Interpreter` is the planner: on every call it walks the definition from the
  start over the recorded steps (replay). Control steps are evaluated inline;
  recorded effect and wait steps contribute their output; the first step
  without a record is planned next. The run state lives only in the execution
  layer.
- Step ids are paths with the iteration: `each[2]/send`, `poll[0]/check`,
  `route[1]/on_b`, `route/default/x`, `fan/left/a`, `guard/catch/report`,
  `guard/finally/tidy`, `check/review`. They are the step part of the
  idempotency key unless the step declares one (AR-13).
- `now` is the start time of the run, so a replay evaluates every expression
  to the same value.
- Expressions run in one helper process per interpreter with an empty
  environment; a request is killed from outside after 50 ms (P-42) and the
  helper is restarted. Every expression is checked against the subset before
  it is sent (AR-07, AR-09).
- Interpolation follows AR-46: a lone `${…}` keeps its type, mixed text uses
  the text rules of `papaia_flow_definition.interpolation`.
- Failures: a step inside `try` or `parallel(join: any)`, or with
  `on_error: continue`, is planned with `on_failure: continue`; its error is
  `steps.<id>.error` for catch and later steps. Any other failed step ends the
  run in the execution layer. `repeat` without `until` becoming true within
  `max` fails with `repeat_limit` (GW-17). A failed expression fails the run.
- Repeatability (AR-13): `llm`, `artifact.get`, `state.get` are `safe`; a step
  with an idempotency key is `idempotent`; every other step is `at_most_once`
  with one attempt unless `retry` says otherwise.
- Kill switch scopes: a provider step `x/y@N` has provider `x` and capability
  `y`; `mcp` has provider `mcp:<server>` and capability `<tool>`; other built-in
  types use their type name as provider.
- Compensation (AR-17): the compensator takes the last pending step, replays
  the definition up to it to rebuild its scope, renders its `compensate` steps
  with the step's own output and runs them; one failure or a step that cannot
  be rendered ends the run in `compensation_failed`.

## Not in M1

- `parallel` and `for` with `max_parallel` run their branches and items one
  after the other; `join: any` takes the first branch that succeeds.
- `subflow` (needs the release registry, M2) and `batch` (mass channels, M4)
  are refused when a definition is loaded. Since then: `subflow` runs per
  ADR 0064, `batch` per ADR 0078.
- Business hours and days (`bh`, `bd`) count as hours and days until the
  calendar exists (since then ADR 0077).
- Providers of M4 (llm, mail, MCP, external providers) are recording
  stand-ins; `artifact.*` and `state.*` are in-memory stand-ins. The mail
  tables of AR-09 come with `mail` in M4.
- Compensation calls have no attempt mark of their own (WP8).
- A replay evaluates all earlier expressions again: cost grows with the length
  of a run. Not measured yet; WP10 measures it.

## Decision record

The client accepted on 2026-11-16 that `repeat` reaching `max` fails with
`repeat_limit` (spec change 18) and that `catch` reads `steps.<id>.error`
(spec change 19); both are part of the definition format.
