---
adr: 0157
title: Held runs after the retries of a step and one key per write
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - engine
  - semantics
supersedes: []
superseded_by: null
---

# ADR 0157: Held runs after the retries of a step and one key per write

> Builds on ADR 0006 (at least once with `needs_review`), ADR 0026 (the run
> model), ADR 0028 (kill switch) and ADR 0116 (continuing at the failed
> step). Specification FL-41 (modul-flow 7.5); requirement FLO-31.

## Context

A step whose target was down for a few minutes failed the run once its
attempts were used (`retryable`, `rate_limited`), and an `at_most_once`
step that was told to try later failed at once. An unclear outcome of a
`safe` or `idempotent` step was sent again without a bound. FL-41 asks
instead: retries as the step says (default 3, exponential from 10 s, at
most 5 min), then the run is "Angehalten" and the responsible person is
told; "Fortsetzen" creates exactly one entry in the target, because every
writing call carries `Idempotency-Key = <run_id>:<step_id>:<attempt_group>`.

## Decision

- **Defaults.** A step without `retry` has three attempts (an
  `at_most_once` step one), exponential backoff with full jitter from
  10 s, capped at 300 s.
- **Hold.** The run is held when
  - a `safe` or `idempotent` step used its attempts with `retryable`,
    `rate_limited` or an unclear outcome (also a lease lost after the
    attempt mark), or
  - an `at_most_once` step answers `retryable` or `rate_limited`: it is
    never repeated by itself, a person decides.

  Held is the run state `paused` with `held_reason = retries_exhausted`
  (no new edge of the run model). The step stays `pending` with its error;
  the run has no lease and names the step, the error class and
  `FLOW-TARGET-UNREACHABLE` (`FLOW-MODEL-UNREACHABLE` for a step with a
  language model). A held run is no failure: no failure handler starts and
  nothing compensates. A declared error path (`try`, `on_error: continue`)
  runs instead of the hold (FLO-31-A4); for an unclear outcome only when
  the step reads (addendum 1).
- **Nothing else releases it.** Neither a released kill switch, a lifted
  restriction (Art. 18) nor an approval moves a held run. Cancelling ends
  it as any paused run.
- **Notice.** Inside the transaction of the hold the execution layer calls
  its hook with metadata only (`HeldRun`); flow-control records a
  notification of kind `held` (urgency `action`, built-in text, no value of
  the run) to the person who started the run and the submitter of the
  release it runs on, once per hold (`held:<run>:<hold>`).
- **Continue.** `POST /runs/{run_id}/continue` with a reason (unknown fields
  refused) needs the right `retry_run` on the run (the starter on the own
  run, an operator on a service run). flow-control checks that the run is
  held, not of a revoked person and not restricted, writes the audit entry
  `continue` with actor and reason (one `papaia.audit/1` row in the stack),
  gives the step its attempts again and queues it. Under a kill switch the
  run waits for the switch.
- **One key per write.** A step without a declared key is sent with
  `<run_id>:<step_id>:0`; the run id is the first attempt of a chain
  (ADR 0116). All attempts of a step and the attempt after continuing
  belong to attempt group `0`, so the target keeps one entry. A deliberate
  second write of the same step (a new attempt group) is not offered.
- A refused connection (`not_sent`) does not use an attempt and is sent again
  (ADR 0006); since addendum 2 with growing pauses, and a declared error path
  runs after a bound.

## Consequences

- The executable model has the flag `held` and the event `continue_held`;
  its invariants add "a held run is paused and holds no lease". The
  conformance test replays it against PostgreSQL.
- Key format changes from `<run>/<step>/0` to `<run>:<step>:0`. Version
  0.1.0 is the first release, so no run in flight carries the old key.
- The run view shows the step a held run waits at with
  `FLOW-TARGET-UNREACHABLE` and offers "Fortsetzen" with the right
  `retry_run`; the console continues the same run over `/continue`.
- Open: a hold after repeated `not_sent` (addendum 2); the joint test of
  FLO-31-A1/A2/A5 on a running stack.

## Addendum 1 (2026-12-31): the error path after an unclear outcome

The decision says that a declared error path runs instead of the hold. The
execution layer did so for `retryable` and `rate_limited`, but held every run
whose last attempt ended unclear: a call that broke off or ran past the time
of the step, or a lease lost after the attempt mark. A `try` around a step
with a language model therefore never saw a gateway that went silent.

After an unclear outcome the target may have acted. What follows depends on
what the step can have done there:

| Repeatability | After the last attempt, outcome unclear |
|---|---|
| `safe` (reads: a model call, `artifact.get`, `state.get`) | the declared error path runs; without one the run is held |
| `idempotent` (a declared `idempotency_key`, usually a write) | the run is held, also inside `try` or with `on_error: continue` |
| `at_most_once` | `needs_review`, unchanged; no error path |

- **Reads take the error path.** Whether the target answered changes nothing
  there, so "no answer" is the whole truth. `catch` and later steps read the
  error class `unknown_outcome`.
- **Writes with a key are held.** The error path would treat a write as failed
  that may have happened: it would tell a person "not filed", or write the same
  thing another way under another key, and a later compensation would leave the
  write out, because only finished steps are compensated. Continuing sends the
  step again with the same key, and the target keeps one entry. This narrows
  the sentence of the decision for this one case.
- Both ways to an unclear outcome (the report of the worker and the expiry of
  the lease) follow the same rule.

Unchanged and open: a write whose last attempt ends `retryable` or
`rate_limited` takes its error path, even when an earlier attempt of the same
step ended unclear. The execution layer does not keep the outcome of earlier
attempts.

## Addendum 2 (2026-12-31): a target that cannot be reached

A step whose target refused the connection was sent again at once and without
an end, about five times a second as seen on a stack where a provider was not
running. A `try` around it never ran, so a workflow that had an answer for this
case stayed silent.

- **Pauses.** The call is sent again after 1 s, doubling to at most 60 s; a
  random part of up to a half is taken off. The run stays `running` and the row
  in the queue becomes due later, so the run model does not change. No attempt
  is used, as before.
- **Error path.** After eight calls that were not sent, about one to two
  minutes, a declared error path (`try`, `on_error: continue`) runs. It reads
  the error class `not_sent`. This holds for writes too: nothing reached the
  target, so "failed" is true.
- **Unless something was sent before.** An earlier call of the same write may
  have acted: a counted attempt of this step, a call before the run was held, or
  one of the run this one continues with the same key. Then the step goes on
  trying, also inside `try`. A step that reads (`safe`) takes the error path in
  any case.
- **Without an error path** the step goes on trying, at most once a minute. A
  provider that restarts or is updated for longer than two minutes costs no run,
  and nobody has to continue one by hand.
- Continuing a held run starts the count again, as it does for the attempts.

Open: whether a step without an error path should be held after a longer time,
so that the responsible person is told. Today the run view shows the number of
calls that were not sent, and nobody gets a notice.
