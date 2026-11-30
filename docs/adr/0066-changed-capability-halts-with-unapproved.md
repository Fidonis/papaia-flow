---
adr: 0066
title: A changed capability halts its steps with unapproved
status: Accepted
date: 2026-11-17
deciders:
  - WilhelmSebastian
tags:
  - releases
  - providers
  - security
supersedes: null
superseded_by: null
---

# ADR 0066: A changed capability halts its steps with `unapproved`

## Context

SE-11: "Ändert sich ein Fähigkeits-Hash oder eine Bindung ohne eigene
Freigabe unter einem aktiven Release, hält der betroffene Schritt mit
`unapproved` an." SE-96 (b) locks a changed capability until a second person
approves it; a maintenance change (new image, same capability set, schema,
trust level and egress; F6 a) pauses nothing. T-40: "Fähigkeiten gesperrt
bis zur Freigabe; unveränderte, genutzte Fähigkeiten laufen weiter."

Until now a new registration of a provider over the API set the whole
provider to `proposed` (ADR 0050), and a proposed provider got no call: every
step of it failed, changed or not. The lock file pinned the capability hash
(AR-42) and drift detection compared it (AR-45), but nothing acted on it at
the call.

## Decision

1. **The approved registration stays in force.** `flow_providers.providers`
   keeps the approved manifest, endpoint and trust level next to the
   registration of record. An accepted registration (shipped provider or an
   approval) is the approved one. A new registration over the API is
   `proposed` and leaves the approved one in force; Flow calls the provider
   at the approved endpoint with the approved trust level until a second
   person decides. A rejected or suspended provider gets no call, as before.
2. **Check at the claim.** Before `flow-control` hands out a step of a
   provider capability it checks, in this order, and halts the step when one
   fails:
   * a pending registration changes the trust level (every capability);
   * the approved registration carries the capability;
   * its hash equals the hash the release pinned in the lock file (drift);
   * a pending registration carries the capability with the same hash.
3. **Halting.** The run pauses before the step with cause `unapproved` in the
   run journal. The claim was not handed out: no call, no attempt counted,
   no secret reference issued. Unchanged capabilities of the same provider go
   on. A maintenance change (same hashes and trust level) halts nothing.
4. **Resuming.** After a provider decision or registration, `flow-control`
   puts runs halted with `unapproved` back in the queue; the next claim checks
   again. A run whose release pinned the old hash stays halted after the
   change is approved: the release has drifted and a new release is needed
   (AR-45). Such a run is cancelled by an operator or ends in `needs_review`
   as any paused run does.
5. A deployment without a lock file (development) is checked against the
   registrations only.

## Consequences

* T-40 holds for actions: the changed capability halts before any call, the
  unchanged one of the same provider runs, and a maintenance change pauses
  nothing (`packages/flow-services/tests/test_capability_approval.py`).
* Runs of a drifted release are created and halt at the affected step;
  AR-45's "no new runs start" is met only in effect (no call), not in the
  count of runs. Refusing the start at the trigger is open.
* Triggers are not covered: a provider with a pending registration still
  gets no session and delivers no events until the decision (ADR 0050), so
  its unchanged triggers pause as well. This is stricter than T-40 and stays
  until the session check compares capability hashes per trigger.
* A maintenance change still needs the second person for the registration
  (ADR 0050); SE-96 (a) asks for a signature check plus one administrator.
  Without a check of image signatures in Flow, the stricter rule stays.
