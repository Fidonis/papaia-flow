---
adr: 0116
title: Recover runs - retry from the failed step, failure handler, bulk operations, watchdog
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - engine
  - api
  - operations
supersedes: null
superseded_by: null
---

# 0116. Recover runs: retry from the failed step, failure handler, bulk operations, watchdog

## Context

A retry started the whole run again (AR-30 asks for a retry from the failed
step). A failed run told nobody unless each workflow built that itself. An
incident with many runs was worked off one call at a time, runs were found
only by workflow and state, and a wait that was never woken or a schedule
that stopped firing stayed unseen. Two patterns of event-driven workflows
were missing: one run per business key that the first event starts and later
events reach, and a wait for the first of several signals.

## Decision

### Retry from the failed step (AR-30)

`POST /runs/{id}/retry` takes `{"from": "failed_step"}`; without it, or with
`"start"`, it is the full restart it was. The command line has
`flow run retry --from-failed-step`.

- The retry is a **new run of the same deployment digest**, seeded with the
  step records of the old run that succeeded (shown with `attempts` 0). The
  planner replays them from their recorded output and plans the first step
  that did not succeed. The old run is not changed.
- A resumed step **keeps its idempotency key**: the run part of the key is
  the first run of the chain (`origin_run`), so `<origin>/<path>/<n>` is the
  key the first attempt used. `retry_of` names the run continued.
- The start key is `resume:<run id>`: the same request again, also with a
  new idempotency key, answers with the same run. A resumed run that failed
  can be continued in turn.
- The planner sees the start time of the first run (`plan_time`), so a
  replay computes the same values. It also sees `origin_run`, so the
  settings the first run was pinned to (ADR 0117) stay those of the chain.
- The deployment must still be active, as for the full retry. A `caller`
  run needs the token of the person, as a start does. The budget of
  language model steps counts per run and starts anew.
- The retry is refused where it is not sound:

| Reason | Code |
|---|---|
| the run has not ended, or succeeded; another unfinished run was started for the correlation of its signal-or-start trigger (`live_run`) | `FLOW-API-CONFLICT` |
| retention or erasure removed the recorded outputs | `FLOW-RUN-ERASED` |
| processing is restricted | `FLOW-RUN-RESTRICTED` |
| compensation undid the succeeded steps (`compensated`), a call was marked and never reported (`unclear_call`), a subflow or batch stands behind the step (`run_of_runs`), the run has a fixed plan (`not_planned`) | `FLOW-RUN-RESUME-UNSOUND`, with `reason` |
| the kept records alone end the run again | `FLOW-RUN-RESUME-NOTHING` |

### Error classes

The engine records on a run that fails or times out the step, an error class
and, if the error names one, a code of at most 100 characters
(`failed_step`, `error_class`, `error_code`). The classes are stable:

- of a step: `retryable`, `rate_limited`, `invalid_input`, `auth`,
  `forbidden`, `not_found`, `conflict`, `permanent`, `unknown_outcome`,
  `not_sent`;
- of a wait or a run: `timeout`, `run_timeout`;
- of the plan: `expression`, `invalid_input`, `repeat_limit`,
  `subflow_failed`, `subflow_unresolved`, `batch_failed`,
  `batch_frame_too_large`, `batch_unknown`, `unexpected_state`,
  `ended_failed` (an `end@1` with outcome failed), `failed` (nothing more
  is known).

### Failure handler

`spec.on_failure: {workflow, channel?}` names a workflow that is started
when a run fails or times out. The installation names a default with
`FLOW_FAILURE_HANDLER`.

- The engine writes a notice in the transaction that ends the run;
  flow-control starts the handler in its round. The start key
  `on-failure:<run id>` makes it once.
- The handler gets an event of source `urn:papaia:flow:failure` with
  `workflow`, `folder`, `deployment_digest`, `run_id`, `state`,
  `failed_step`, `error_class`, `error_code`, `started_by`, `link`
  (from `FLOW_PUBLIC_URL`), `channel` and, when the run stands for several
  failures, `further_failures` - **never input, output or the error
  text**.
- No handler for: a run a person cancelled; a handler run (no recursion);
  a chunk run of a batch; a subflow child unless it declares one itself
  (the default answers for the parent).
- The handler must be active, run in `service` mode and have a
  `workflow@1` trigger; otherwise the notice records why nothing started
  (`handler_not_active`, `handler_no_trigger`, `handler_mode`,
  `no_handler`). A started handler is one entry `run.failure_handler` in
  the governance chain.
- The declaration is the capability `workflow:<name>:on_failure`, so it
  shows in the capability diff of a release.
- Nothing starts during an emergency stop; the notices stay pending.
- One failure never holds up another, and the handler round never holds up
  the control round. A handler that admits no further run (`concurrency`
  with `on_conflict: reject`) leaves its notice pending; a later round
  starts the handler once a run of it has ended. A start that fails for
  another reason is tried in three rounds and then recorded as
  `handler_start_failed` with a chain entry. The count is held in memory, so
  a restart of flow-control tries three more times. A round looks at up to
  1000 pending notices, oldest first.
- A bound per failed workflow keeps a burst of failures (a bulk retry whose
  runs fail again, an outage of a target system) from flooding the handler:
  at most `FLOW_FAILURE_HANDLER_BURST` handler runs (default 10) within
  `FLOW_FAILURE_HANDLER_WINDOW_S` seconds (default 600). The last run the
  bound leaves stands for every failure of the workflow that is pending
  then: it is started for the newest of them and its event carries
  `further_failures`, the count of the others; their notices are recorded
  as `collapsed` with that handler run, and the chain entry names the
  count. Failures beyond the bound stay pending for the next window. The
  count is read from the notices, so it survives a restart. A handler that
  wants the single runs finds them with `GET /runs?workflow=...&state=failed`.
- The control round runs each of its parts on its own: a part that raises
  is logged, counted in `failed_parts` of the round and tried again in the
  next round, and the parts after it run. Two things stay coupled on
  purpose: the hold after a restore is read first and its failure ends the
  round, and export, anchor and federation of the governance chain remain
  one part because the anchor must follow the export.

### Bulk operations

`POST /runs/bulk` with `action` (`cancel`, `retry`,
`retry_from_failed_step`), a `filter` with at least one criterion, a
required `max` (1 to 500), a `reason` and optionally `dry_run`.

- Runs the caller may not see do not count. Each other run is decided as
  for its single call; what is not allowed is skipped with the code of the
  refusal.
- More matches than `max` refuse the whole call with
  `FLOW-RUN-BULK-OVER-MAX` and the count; `dry_run` answers the counts only.
  A filter that matches exactly 500 runs is served with `max: 500`; the
  call is refused only when a run beyond the 500 matches.
- flow-control executes run by run; a run that cannot be changed is
  skipped with its reason. `caller` runs are not retried in bulk
  (`FLOW-RUN-BULK-CALLER`).
- One entry `run.bulk` in the governance chain per call with count,
  skipped, matched and the names of the filter criteria (not their values:
  a business key may be personal data). Each run keeps its own audit entry.

### Run search

`GET /runs` also filters by `key` (start key, concurrency key, correlation
of the current wait or of a signal-or-start run), `error_class`, `digest`, `folder`, `since`,
`until`, `retry_of` and `stuck`.

### Watchdog

A round of flow-control, at most once a minute, flags runs: a wait whose due
time passed by more than `FLOW_WATCHDOG_OVERDUE_S` (`wait_overdue`), an
approval or signal wait without due time older than
`FLOW_WATCHDOG_LONG_WAIT_S` (`wait_long`, default 7 days), a ready step no
worker took for `FLOW_WATCHDOG_QUEUE_AGE_S` (`queue_age`); the other two
default to 5 minutes. A schedule subscription is late when the planned time
after its position passed more than `FLOW_WATCHDOG_SCHEDULE_LATE_S` ago.
Each new flag is one governance entry (`run.stuck`, `schedule.late`); the
metrics are `flow_runs_stuck{reason}` and `flow_schedules_late`;
`GET /runs?stuck=true` lists the runs. The watchdog starts and ends nothing.

### Signal-or-start

A trigger with `signal: {name, correlation, or_start: true}` starts a run
when no run waits for the correlation. The start carries a key
(`signal:<workflow>:<name>:<correlation>`, a long correlation as its hash)
that the database admits once among unfinished runs: of two events at the
same time one starts the run and the other finds it. A run continued at its
failed step takes the key of the run it continues, so an event that arrives
before it reaches its wait finds it and starts no second run. When another
run was started for the correlation after the failure, the retry from the
failed step is refused (`live_run`): that run stands for the correlation.

### Choice of signals

`wait_signal@1` takes `signals: [a, b]` (2 to 16) in place of `signal`.
The first signal that arrives continues the run; the output is
`{signal, payload}`. With a single `signal` the output is unchanged.

## Consequences

- **Positive**: no succeeded step runs twice on a retry from the failed
  step, and the failed step repeats under its old key, so a provider that
  honours the key does not repeat an effect either. Failures reach a place
  without each workflow building it. Additive: new columns and fields only
  (engine migrations `0012_recovery.sql`, `0013_failure_notice_window.sql`).
- **Negative**: a `wait until` replayed long after `plan_time` is due at
  once. A provider that ignores idempotency keys can repeat the effect of
  the failed step, as with any retry. `error_code` is a short value a
  provider chose; it is bounded, not interpreted (revised by amendment 2).
- **Neutral**: runs that ended before the migration have no error class and
  start no handler.

## Alternatives considered

- **Reopen the failed run** - a finished run is immutable (journal, audit,
  retention); a new run keeps both histories.
- **A new idempotency key for the resumed step** - would repeat an effect
  the first attempt may have had.
- **Handler started inside the engine transaction** - the engine knows no
  deployments; an outbox row and a round keep the boundary.
- **Payload in the handler input** - would move data of a higher class
  into a workflow released for another.
- **Bulk without a ceiling, or truncating at `max`** - a filter that is
  wider than meant must fail, not act on an arbitrary part.
- **Buffering a signal for a run that has not reached its wait** - see open
  points.

## Open

- An event of a signal-or-start trigger that arrives after the run was
  started and before it reaches its wait finds the run and is recorded
  with it, but is not kept for it as a signal.
- The set of late schedules is held in memory; after a restart of
  flow-control a schedule that is still late is reported once more.
- No alert rule on the new metrics, no editor form for the new fields, no
  bulk command on the command line.
- Steps were driven through the execution layer in the tests: checked
  against a stand-in of the worker and of the provider (the demo provider),
  not on a live system. Thresholds of the watchdog are defaults, not
  measured values.

## References

- AR-30; ADR 0027 (execution layer), ADR 0078 (batches), ADR 0095
  (signalling triggers).
- `packages/flow-engine/tests/test_recovery.py`,
  `packages/flow-interpreter/tests/test_recovery_runtime.py`,
  `packages/flow-services/tests/test_recovery_api.py`.

## Amendments after the security review

1. **A retry counts against the quotas of run starts (ADR 0117).** A retry
   in bulk (`retry`, `retry_from_failed_step`) and the single retry from
   the failed step start runs, so flow-control routes them through the
   same quota check as a start (`Quotas.started`), with the person who
   retries as the starter. The single call answers `429` with
   `FLOW-QUOTA-RUNS-EXCEEDED` or `FLOW-QUOTA-CONCURRENT-EXCEEDED` and
   `Retry-After`. In a bulk operation a run the quota refuses is skipped:
   its entry in `skipped` carries the quota code as `reason`, the scope and
   limit as `detail` and `retry_after` in seconds; the runs before it stay
   started, the call itself answers `200`, and the entry `run.bulk` counts
   it among the skipped. A run that an earlier call of the same retry
   already started is found again (by the key of the bulk command, or as
   the continuation of its run) and is neither counted nor refused.
2. **The error code is a code of the catalogue or a fixed value.** The
   code came from the error detail of the provider, so run metadata and the
   event of the failure handler could carry any text of at most 100
   characters, also data of the run, against "never run data". The engine
   keeps a code only when it has the shape of a catalogue code
   (`FLOW-` and upper-case parts joined by `-`, at most 100 characters);
   anything else a provider names becomes `other`; no code stays no code.
   The error detail of the step itself is unchanged and stays where step
   outputs are. Codes of providers outside that shape are no longer
   visible in the run list and the handler event.
