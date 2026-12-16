---
adr: 0185
title: Test data of a step and a trial run up to a step
status: Proposed
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - console
  - test-run
supersedes: null
superseded_by: null
---

# ADR 0185: Test data of a step and a trial run up to a step

> Proposal. Extends ADR 0163 (the test run) and ADR 0180 (reading steps of a
> test run on a worker). Nothing of ADR 0179 (the silent sign-in) changes.

## Context

An author who builds a longer workflow tests it many times. Each trial run
so far needed a sample for every reading step in the request, or a live read
under the person, and always walked to the end. Authors asked to keep the
output of a step once and reuse it, to stop after the step they are working
on, and to try the input of a run that went wrong.

## Decision

1. **Test data lives in the step.** A step keeps its test data in
   `ui.test_output`. `step:/ui` is non-behavioural (`NON_BEHAVIOURAL`), so
   test data never changes the behaviour digest and never needs a new review
   of its own. It is part of the draft and visible to reviewers, so the
   console tells the author not to enter real personal data.
2. **The console sends it as samples.** A trial run of the editor sends the
   test data of the draft as `samples` (the field of ADR 0163, same bounds).
   A step with a sample is answered by it, **also when the trial run reads
   live**: the read is not queued. The step is marked `fixed: true`.
3. **Keeping an output.** In the result of a trial run, "Als Testdaten
   festhalten" copies the output of a step into its test data. It is offered
   only when the whole walk holds no real data: not when any step read live
   (`read: true`), since later steps derive from that read, and not when the
   trial run took the input of a real run (decision 5; the tab notes it in
   its session storage and an unknown note counts as real). Real data of a
   system does not belong in a draft, which reviewers see and a bundle
   carries.
4. **Only steps the walk answers one by one.** The planner runs built-in
   kinds inline (`switch`, `for`, `repeat`, `parallel`, `try`, `block`,
   `set`, `transform`, `validate`, `subflow`, `batch`, `end`); they never
   reach the walk as a step of their own. So test data is offered and sent
   only for a step that calls a system, and a wait or an approval is
   answered by the trial run itself.
5. **A trial run up to a step.** `until` (a step id, the pattern of step ids)
   stops the walk after that step; the steps after it are `not_reached`. It
   must name a step the walk answers one by one; flow-api refuses any other
   (`FLOW-API-INVALID-REQUEST`) and the console offers no other. The answer
   carries `until` only when the walk did stop there: a step on a way the
   walk does not take never stops it.
6. **The input of a past run.** The run page offers "Im Editor mit diesen
   Daten testen" for an input the person may see (the payload view of the
   run). The input goes to the editor of the workflow in the session storage
   of the tab, is read once and removed, and opens the trial form with it. It
   never enters the address, the draft or the history.

## Consequences

* An author tests the part they work on without a reading system and
  without walking the whole workflow.
* Test data of a reviewed version stays with it; a reviewer sees it as part
  of the draft.
* Starting a trial run in the middle of a workflow is done with test data
  for the steps before; there is no separate "start at" entry point.

## Alternatives considered

* **Test data beside the draft** (a table of its own). Rejected: one more
  store with its own rights, and the data would not travel with a bundle.
* **Copy the outputs of a past run into the draft.** Rejected for the reason
  of decision 3.
* **The run input in the address.** Rejected: addresses end in logs and the
  browser history.

## Open questions

* None.

## References

* ADR 0163, ADR 0170, ADR 0180
* `packages/flow-services/src/papaia_flow_services/trial.py`
* `apps/console/src/editor/testData.ts`, `apps/console/src/trialHandoff.ts`
