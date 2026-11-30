# Recovery of runs

## Continue and repeat

```sh
flow run retry 4711                      # a new run from the start
flow run retry 4711 --from-failed-step   # keep what succeeded (ADR 0116)
flow run bulk retry --workflow invoice-check --state failed --max 50 \
    --reason "provider was down" --dry-run
flow run bulk resume --error-class retryable --since 2026-01-10T00:00:00Z --max 200 \
    --reason "provider was down"
flow run bulk cancel --workflow old-import --state waiting --max 100 --reason "retired"
```

A bulk call needs a filter, a ceiling (`--max`, at most 500) and a reason;
`--dry-run` answers what it would touch. Every run is decided as in the
single call. Retries and resumed runs count against the quotas like a start
(docs/operations/limits.md); a run a quota refuses is skipped and named
with the quota's code.

## Failure handlers

A workflow names `on_failure: {workflow: <name>}`; `FLOW_FAILURE_HANDLER`
names the handler of every workflow without one. The handler is a workflow
with a `workflow@1` trigger and receives the redacted facts of the failed
run and, with `FLOW_PUBLIC_URL` (`https`), a link to it. The shipped
template `s1-failure-notice` tells a role and, if wanted, the person who
started the run:

```sh
flow setting set failure-notice owner_role=flow-operator
flow setting approve failure-notice 1 --reason "operators own failures"
```

Templates are listed by `GET /templates`; apply the definition of
`s1-failure-notice` like any other (`flow workflow apply`).

A handler that fails starts no handler. A workflow whose runs fail in a row
starts at most `FLOW_FAILURE_HANDLER_BURST` handler runs (default 10) within
`FLOW_FAILURE_HANDLER_WINDOW_S` seconds (default 600); the last one names
the count of the failures that followed.

## What did not arrive

```sh
flow dead-letter list
flow dead-letter list --kind notification --limit 20
```

One read-only view (`GET /dead-letters`, ADR 0119) of failed deliveries of
notifications (`notification`), quarantined events of add-on links
(`link_event`), events dropped by an overflow rule (`event`), runs in
`needs_review` (`review`) and failed runs (`run`). Each line names its age,
a reason code and the existing operation that drives it again; an entry is
shown only to who may use that operation. The totals of the installation
are the metric `flow_dead_letters{kind}` of flow-control.

## Events between workflows

`emit@1` hands an event to the workflows that wait for it with the trigger
`workflow/event@1`. The provider `workflow` behind that trigger is built in:
flow-control registers it as accepted at every start; it has no process, no
network and no setting.

## Watchdog

flow-control flags runs that do not move and schedules that did not fire.

| Setting | Default | Flags |
|---|---|---|
| `FLOW_WATCHDOG_OVERDUE_S` | 300 | a step past its time limit by this long |
| `FLOW_WATCHDOG_LONG_WAIT_S` | 604800 | a run waiting for a person or a signal |
| `FLOW_WATCHDOG_QUEUE_AGE_S` | 300 | a ready step no worker took |
| `FLOW_WATCHDOG_SCHEDULE_LATE_S` | 300 | a schedule past its planned time |

`flow run list --stuck` lists the runs; `flow_runs_stuck{reason}` and
`flow_schedules_late` feed the alerts `FlowRunsStuck` and
`FlowSchedulesMissed` (runbooks.md).
