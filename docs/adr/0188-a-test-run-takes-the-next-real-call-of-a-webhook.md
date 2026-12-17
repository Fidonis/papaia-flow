---
adr: 0188
title: A test run takes the next real call of a webhook
status: Proposed
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - test-run
  - webhook
supersedes: null
superseded_by: null
---

# ADR 0188: A test run takes the next real call of a webhook

> Extends ADR 0163 (the test run) and ADR 0185 decision 6 (the input of a
> past run). Nothing of the receiver (`webhook/receive`, TB1) changes.

## Context

An author who builds a workflow started by a webhook needs the exact shape
of what the sending system calls with. Typing a sample by hand is error-prone.
A second "test address" beside the real one would be a second way in that
has to be secured like the first.

## Decision

1. **Recording instead of a second address.** In the editor, "Nächsten
   Aufruf mitschneiden" asks flow-api to record the next call of a webhook
   trigger of this workflow. The recording lasts at most 10 minutes and
   ends with the first call.
2. **The receiver stays as it is.** The call arrives at the existing hook,
   is verified by its profile and starts a run as always. flow-api copies the
   input of the run started by that call into `flow_api.trial_captures`; no
   call is answered, held back or changed because of a recording.
3. **Only for those who may see it.** A recording is offered and handed over
   only to a person whose payload view of that run is full (ADR 0185
   decision 6); else the console says that the input exists but may not be
   shown. The copy belongs to the person who started the recording.
4. **Kept short.** A recorded input is kept at most 24 hours and removed
   earlier when it was used or when the recording person removes it. It is
   never part of the draft, the bundle or the address; the console hands it
   to the trial form as in ADR 0185 decision 6.
5. **Only an active hook can be recorded.** A workflow that has never been
   activated has no hook; the console says so and offers the sample input of
   the trigger as today.

## Consequences

* The author tests with exactly what the system sends.
* A recording never becomes a way to receive calls without verification.

## Alternatives considered

* **A second test address.** Rejected: a second entry point with its own
  secrets and checks.
* **Holding the call back during a recording.** Rejected: a real event
  would be lost to the workflow.
