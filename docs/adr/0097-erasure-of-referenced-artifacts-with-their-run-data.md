---
adr: 0097
title: Erasure of referenced artifacts with their run data
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - privacy
  - gdpr
  - artifacts
supersedes: null
superseded_by: null
---

# ADR 0097: Erasure of referenced artifacts with their run data

## Context

ADR 0096 left an open finding. An accepted event marks the artifacts it
names (`flowartifacts`) as `referenced` with `expires_at = NULL` (claim
check, ADR 0090). Nothing deleted them afterwards:

- the retention purge (ADR 0088) erased the payload of the run, but the
  bodies, mail attachments and other uploads the run was started with
  stayed in `flow_providers.artifacts`;
- the data-subject erasure (ADR 0087) did the same;
- an event that started no run (refused by the trigger filter, handed to
  waiting runs as a signal, dropped on overflow, skipped for overlap) kept
  its artifacts too.

Artifacts uploaded for an execution (export pages of `sql` and `docs`,
ADR 0080; mail attachments, ADR 0096) are not marked referenced: nothing in
the product calls `reference_artifact`. They expire after
`ARTIFACT_UNREFERENCED_TTL_S` (24 h). The payload of a run can be erased
before that, by a request or with `FLOW_RUN_PAYLOAD_DAYS = 0`.

A run may read every artifact of the subscription of its trigger
(ADR 0096). A replay (`POST /events/{seq}/replay`) starts a new run with
the same event as input, so it reads the same artifacts. Two events may
name the same artifact.

## Decision

1. **An event holds the artifacts it names** while one of these is true:
   - it is not consumed yet;
   - it started a run (its first run, `events.run_id`, or a replay) and is
     not released;
   - it started no run and arrived less than 24 hours ago
     (`ARTIFACT_UNREFERENCED_TTL_S`, the hold of an unreferenced upload).
2. **An event is released** (`events.released_at`) when every run started
   from it had its payload erased or is gone. Replays are recorded in
   `flow_providers.replays` when the command starts them, so a replay keeps
   the event until it is erased too.
3. **Erasing a run erases its artifacts.** `erasure.erase` (used by the
   retention purge, by data-subject erasure and by the re-erasure after a
   restore) first releases the events of the run and deletes, in one
   transaction:
   - the artifacts its events name that no other event holds;
   - the artifacts uploaded for its executions (`<run>:%`), referenced or
     not, unless an event holds them.

   This happens before the side tables and the engine, so an erasure cut
   off in between is completed by the next sweep (ADR 0088). A run that has
   not ended keeps its artifacts; the engine refuses its erasure.
4. **Events without a run keep their artifacts for 24 hours.** The hourly
   expiry of flow-control (`Registry.expire`) deletes every referenced
   artifact that events name but no event holds any more. This also
   completes artifacts whose last holder was released while another event
   still held them for a time. The hold is the expiry of an unreferenced
   upload: an event that leads to no run should not keep its uploads
   longer than an upload no event names (ADR 0096, decision 6). A replay of
   such an event after the hold finds its artifacts gone and the step is
   refused like one with a foreign artifact.
5. **Records.** The governance entry of a retention sweep (`run.retention`)
   carries the number of artifacts deleted with the erased runs, and each
   `run.erased` of a data-subject request carries the number for its run.
   No reference, name or content enters the chain. The 24-hour expiry
   is counted in the result of the purge like the expiry of unreferenced
   uploads, without a chain entry.
6. **Privileges and boundaries.** flow-control runs all of this with its own
   role. The SQL on `flow_providers` lives in the contract package
   (`papaia_flow_contract.artifact_holds`); whether another run still keeps
   its payload is asked through the execution layer (`ExecutionLayer.run`),
   so no package outside the engine reads `flow_exec`. flow-ingress gets no
   new privilege.
7. **Indexes.** A GIN index on the artifact list of an event and an index
   on the execution of an artifact keep the lookups from scanning the
   tables.

## Consequences

- The artifacts of a run live no longer than its payload; those of an event
  that started no run, at most 24 hours after it arrived (or until it is
  consumed).
- A restore brings artifacts back with the payload; the re-erasure after a
  restore (ADR 0087) and the first purge after it delete them again,
  because both go through `erasure.erase`. Between the restore and that
  erasure they are readable, as the payload is (ADR 0088).
- **Resolved (PLT-66):** runs erased before this change kept their events
  and artifacts. The retention sweep purges them once per installation
  (`artifact_holds.release_leftovers`, task `leftovers` in
  `flow_api.erasure_tasks`, counted as `leftover_events` and `artifacts` in
  `run.retention`); no step by hand is needed.
- **Resolved (PLT-66):** an event that woke a waiting run (a signal) is
  recorded with the woken runs (`flow_providers.signals`). It holds its
  envelope and its artifacts like an event that started a run, and it is
  released when every run it started or woke is erased; before, its
  payload stayed until GW-34 after the woken run was erased.
- **Resolved by ADR 0106:** the envelope of an event (the trigger payload,
  equal to the run input) loses its payload with the release of its run
  and after GW-34 at the latest.
- **Open:** artifacts are not encrypted per run; erasure by destroyed keys
  (DS-02, OP-110) is not built.

## Verification

- `packages/flow-services/tests/test_artifact_erasure.py` (DB):
  erasure with a shared artifact, replay holding the artifacts, the 24-hour
  hold of events without a run, the retention purge with the counts in the
  chain, re-erasure after a restore, a run not ended.
- `packages/flow-services/tests/test_erasure_restore_db.py` (DB): no marker
  of an erased run in a dump of every table (envelopes of the starting and
  the waking event, run input, step outputs, artifact); the signal event
  held until its woken run is erased; the one-time purge of leftovers.

## References

- Spec part 3: DS-02, DS-09, AR-62, P-19, T-59
- ADR 0080 (export pages), ADR 0087 (data-subject requests), ADR 0088
  (retention purge), ADR 0090 (claim check), ADR 0096 (input artifacts)
