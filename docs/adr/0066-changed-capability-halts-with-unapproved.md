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

## Addendum 1 (2026-12-26): a new release of Flow

Decided by WilhelmSebastian on 2026-12-26 (issue 206).

SE-11 and the decision above are about a capability that changes under a live
release without an approval. A new release of Flow installed by the operator
was not treated. It changes the hash of shipped capabilities also where
nothing a released workflow relies on changes: the hash covers the texts in
the schemas, and a new optional input or a new field in the result changes
it. Between release 0.2.0 and the state of 2026-12-26 every one of the 26
shipped capabilities had another hash; by point 4 every live workflow using a
shipped provider would have halted after the upgrade until it was released
again.

1. **A compatible change of a shipped capability halts nothing.** With every
   release the repository records the capabilities it ships
   (`deploy/released-capabilities/<version>.json`, `make capability-release`,
   checked at the version tag). `scripts/capability_compat.py` compares each
   of them with the capability shipped now and writes the earlier hashes that
   stay valid to `papaia_flow_services/compatible_capabilities.json`
   (`make capability-compat`; `make lint` fails when the file is out of
   date).
2. **What counts as compatible.** Effect, repeatability and egress are equal.
   What a step sends (input, configuration): no property is removed, nothing
   becomes required, no value of an `enum` is removed, limits only widen.
   What a step gets (result, event): no property is removed, nothing promised
   as `required` is dropped, no value is added to an `enum`. Texts (`title`,
   `description`, `examples`) and the keys the editor shows a field by
   (`x-title`, `x-description`, `x-order`, `x-level`, `x-widget`,
   `x-suggestions`, `x-enum-titles`) do not count. Everything else, also
   what the rule cannot judge, is a change that halts.
3. **A checked exception is written down.** A change the rule cannot judge
   and a person has checked stands in
   `deploy/released-capabilities/accepted.json` with its reason, per
   capability. An incompatible change gets a new major
   (`files/write_file@2`); the old one stays shipped while releases use it.
4. **At the claim.** A step whose release pinned an earlier hash goes on when
   the provider has the trust level `platform`, the approved capability has
   the hash of this release, and the table names the pinned hash for it.
   Every other check of the decision stays: a pending registration that
   changes the capability or the trust level halts, a provider that is not
   shipped is compared by hash alone, and an unknown hash is drift.
5. The lock file of the release is not rewritten: the release record keeps
   what was approved.

6. **At the start.** flow-control names in its log every live workflow whose
   release pinned a capability the approved registration does not answer,
   with the capability. The list is a help; a failure to build it does not
   stop the start.

7. **Before the upgrade.** `flowctl upgrade` asks the image of the new
   version, after loading it and before anything restarts, which live
   workflows halt (`papaia_flow_services.upgrade_check`), and prints them.
   It does not stop for them: the operator has the backup and the way back,
   and a workflow that halts runs again with a new approved version.

Not decided here: telling the persons concerned when a run halts with
`unapproved`, and showing that list in the console. `make check-capability-compat` prints the released capabilities
that halt, for the notes of the release.
