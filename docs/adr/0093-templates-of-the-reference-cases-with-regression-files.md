---
adr: 0093
title: Templates of the reference cases with regression files
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - templates
  - testing
  - demo
supersedes: null
superseded_by: null
---

# ADR 0093: Templates of the reference cases with regression files

## Context

FA-03 makes R1 to R8, A1 to A12 and X1 the acceptance cases of 1.0. Each
case is a template with a regression file in the repository, runs green
in CI and uses no `code` step. FA-29 offers the same templates in the
editor. FA-15 asks for dry runs with fixtures and a virtual clock.

Until now only a few cases existed, as validator fixtures. Nothing ran
them.

## Decision

- **Location.** Templates live in `papaia_flow_definition.templates`, one
  directory `<case>-<name>` each, holding `workflow.yaml` and
  `regression.yaml`. They ship with the package, so API and editor can
  offer them.
- **Placeholders.** Connections, roles and service identities in a
  template are placeholders that an installation replaces. A template
  names no host and holds no secret (AR-12).
- **Format `flow.regression/1`.** A case gives:
  - the trigger event;
  - the final result of every step the run reaches;
  - what is expected: whether the trigger filter admits the event, the
    planned steps in order, the outcome and optionally the output.
- **Replay** (`papaia_flow_interpreter.regression`):
  - The planner decides as in a real run; the results come from the
    file.
  - The clock is the case's start time, so timers elapse at once.
  - A failed run compensates its finished steps in reverse order (AR-17).
  - No database and no provider take part. This is the dry run of FA-15
    for templates.
- **API.** `GET /api/v1/templates` lists the templates and
  `GET /api/v1/templates/{template}` returns one, for authors (`edit_draft`).
  The editor starts a draft from it (FA-29).
- **CI.** `test_templates.py` validates every template, refuses `code`
  steps and replays every case. Every template shows at least two paths.

## Findings while writing the templates

- **The trigger filter `when` was never evaluated.** It was validated
  only. The consumer now asks the filter before it starts a run. A
  refused event is audited as `skipped_filter`, and a filter that fails
  to evaluate admits nothing.
- **The output of `validate@1` is `{valid, value}`** (plus `approved`
  after a review). The X1 example in part 1.7 of the specification reads
  `steps.gate.output.machine_id`. The template reads
  `steps.gate.output.value.machine_id`. The step is not changed.
- **`validate@1` with `on_reject: approval` named nobody who decides.**
  It now carries `review` with assignees, due time and escalation
  (ADR 0094, spec change 35).
- **Signals came only from subflows and batches** (FA-35). Provider
  events, forms and the API can now signal (ADR 0095). A12 runs on the
  `mail` provider.
- **A wait that times out is not compensated.** A due approval or signal
  ends the run as `timed_out`, and part 1.3 compensates only `failed`
  and `cancelled`. A2 therefore keeps its effects when nobody answers.
  Fixed by ADR 0107 (spec change 36 decided): a wait deadline fails the
  step, and A2 is compensated when no contract arrives within 30 days.
- **Mail attachments did not reach a workflow.** The `mail/received@1`
  event names attachments only (index, name, type, size), and no step could
  read an artifact except `batch@1`. A1 now fetches each PDF with
  `mail/attachment@1` and reads it with `docs/pdf_text@1` (ADR 0096). A5
  needs no content: `files/move_file@1` gives the checksum.
- **Expressions had no join or encoding** (AR-09). The template stage now
  has bounded pure functions: `join`, `base64.encode`/`decode`, `table`,
  `htmlTable` and `htmlEscape` (ADR 0103). A7 renders its table in the mail
  body without `docs/csv_write@1`; its regression file compares the rendered
  body (`expect.config`).
- **A `repeat` body could not read a step of the round before**
  (`FLOW-EXPR-FORWARD-REFERENCE`). It now reads it as `previous.<id>`;
  `steps.<id>` keeps its meaning (ADR 0105). A12 takes the next question
  from `previous.again` instead of the workflow state.
- **A manual start carried no person field** in its event. The start event
  of the API now names the person by id as `trigger.started_by`; the
  validator allows the read only when every trigger is started by a person
  (ADR 0104). R4 tells the requester the outcome this way.
- **Limits of the replay.** It does not check rendered configuration
  against the provider, escalation timing, quorum or business time; the
  DB tests of the execution layer cover those.

## Consequences

- A change to the planner that alters a reference case fails CI with the
  case's name and the difference.
- The replay checks planning, not providers. The end-to-end run of the
  cases against a test installation on all three delivery routes is
  B-03. It runs in the dev stack (`make dev-demo*`) for the cases that
  have a demo, and is otherwise open.

## Verification

- `packages/flow-interpreter/tests/test_templates.py` covers every
  template and the replay itself (compensation, failed compensation,
  differences, timer, malformed files).
