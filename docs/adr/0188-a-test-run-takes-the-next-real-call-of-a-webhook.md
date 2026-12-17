---
adr: 0188
title: A test run takes the next real call of a webhook
status: Accepted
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

1. **Waiting instead of a second address.** The trial form of a workflow
   started by a webhook (`webhook@1` or `webhook/receive@1`) offers
   "Nächsten Aufruf abwarten". The console waits at most 10 minutes for the
   next run of the workflow and ends with the first one.
2. **The receiver stays as it is.** The call arrives at the existing hook,
   is verified by its profile and starts a run as always. No call is
   answered, held back or changed because someone waits for it.
3. **Read through the run view.** The console takes the input of that run
   through `GET /runs/{id}`, so the payload view decides: only a person who
   sees the payload of that run in full gets the input; anyone else is told
   that a call came but its data may not be shown. A workflow with several
   triggers takes its next run, whichever trigger started it.
4. **Nothing is stored.** The input goes into the trial form only, never
   into the draft, the bundle, the address or a store of its own; the run it
   came from keeps it under its own retention. A trial run with it is marked
   real (ADR 0185 decision 3), so its outputs are never kept as test data.
5. **Only an active hook can be recorded.** A workflow that has never been
   activated has no hook; when no call comes, the console says that the
   workflow has to be active.

## Consequences

* The author tests with exactly what the system sends.
* A recording never becomes a way to receive calls without verification.

## Alternatives considered

* **A second test address.** Rejected: a second entry point with its own
  secrets and checks.
* **Holding the call back during a recording.** Rejected: a real event
  would be lost to the workflow.
* **A copy of the input in a store of flow-api.** Rejected: the run already
  keeps it under its retention and view rules; a copy would need both again.
