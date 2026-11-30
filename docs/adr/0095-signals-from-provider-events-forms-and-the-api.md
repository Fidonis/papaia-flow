---
adr: 0095
title: Signals from provider events, forms and the API
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - signals
  - triggers
supersedes: null
superseded_by: null
---

# ADR 0095: Signals from provider events, forms and the API

## Context

FA-35 says that signals come from provider events, forms and the API. Its
acceptance case is A12: the reply mail wakes exactly the waiting run, and a
signal with another key wakes none. Part 1, section 1.7 counts the
assignment of incoming events to `wait_signal` as part of the trigger
contract in 1.0.

The engine woke the correlated run, but only Flow's own subflows and
batches could send a signal. No event, form or API call reached it.

## Decision

- **Signalling trigger.** A provider trigger may carry
  `signal: {name, correlation}`.
  - Its events start no run. After the filter `when`, the consumer
    computes the correlation from the event and wakes the runs of the
    same workflow that wait for `name` with that correlation.
  - The audit records `signalled` (with the woken runs), or
    `signal_unmatched` when none waits, or `signal_failed` when the
    correlation cannot be computed.
- **Scope.** A signal from outside wakes only runs of the workflow it
  belongs to. `deliver_signal` takes the workflow, so one workflow's
  events or callers can never wake another's runs, nor runs in another
  folder.
- **API.** `POST /api/v1/workflows/{name}/signals` with `signal`,
  `correlation` and an optional `payload`.
  - It needs the right to start the workflow, and an idempotency key.
  - Forms post through it.
  - The governance chain records the workflow and the signal name. The
    correlation is left out, because it can name a person.
- **Validator.**
  - `FLOW-SIGNAL-UNKNOWN`: the name must belong to a `wait_signal` step of
    the workflow.
  - `FLOW-SIGNAL-TRIGGER-TYPE`: only provider triggers signal.
- **Replay** (ADR 0093). A case of a signalling trigger expects
  `signal: {name, correlation}`. A12 shows the reply waking its run, and
  an automatic reply waking nothing.

## Consequences

- A12 runs on the `mail` provider of WP3. Requests and replies come from
  the same mailbox and are told apart by the filter: a new conversation
  has `thread_id == message_id`.
- A wait that is never answered fails its step with class `timeout` at its
  deadline (ADR 0107), so `try` and compensation can handle it.

## Verification

- `packages/flow-services/tests/test_api.py::test_a_signal_wakes_only_the_correlated_run_of_its_workflow` (DB).
- `packages/flow-contract/tests/test_flow_side.py::test_events_of_a_signalling_trigger_wake_runs_instead_of_starting` (DB).
- `packages/flow-interpreter/tests/test_planner.py::test_a_signalling_trigger_computes_its_correlation`.
- `packages/flow-definition/tests/test_validator.py::test_a_signalling_trigger_feeds_a_wait_of_its_workflow`.
- Template `a12-llm-classification`.
