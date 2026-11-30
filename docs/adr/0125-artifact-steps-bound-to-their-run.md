---
adr: 0125
title: Artifact steps bound to their run
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - artifacts
  - engine
  - security
supersedes: null
superseded_by: null
---

# ADR 0125: Artifact steps bound to their run

## Context

The built-in steps `artifact.put@1` and `artifact.get@1` exist in the
schema since WP5, but only as a stand-in:

- In the deployed system neither step runs. flow-control did not execute
  them itself, and the worker has no handler for them, so both failed with
  `unknown_provider`.
- The stand-in of the interpreter (`MemoryArtifacts`) keeps one store per
  executor and returns any blob whose content address is known, whatever
  run put it. The address is the hash of the content, so anyone who knows
  or guesses the content can compute it.

ADR 0096 bound artifacts handed to a provider step to the run
(`artifact_not_of_run`), and ADR 0097 erases artifacts with the run data.
ADR 0121 (fourth step) therefore refused `artifact.get` as a source of an
answer to a webhook caller: nothing bound what it reads to the run's class.

## Decision

1. **Executed by flow-control.** Both steps run in flow-control at the
   claim, like `state.*` (ADR 0076): workers have no database (B-04), and
   the steps never go to a worker. Without the executor (a protocol built
   without it) they fail `artifact_unavailable`; they are never handed out.
2. **The store of ADR 0096.** `artifact.put` writes into
   `flow_providers.artifacts`, bound to the execution of the step
   (`<run>:<step>:<attempt>`), never to a subscription, unreferenced:
   - it expires after `ARTIFACT_UNREFERENCED_TTL_S` (24 h) like an upload
     of a provider, and is erased with the run data (ADR 0097, the rule for
     uploads of the run's executions applies unchanged);
   - at most 25 MiB (GW-02, `FLOW-ARTIFACT-TOO-LARGE`);
   - a string is kept as `text/plain`, anything else as JSON
     (`application/json`); an author may name another text or JSON media
     type;
   - output `{ref, sha256, size, media_type, expires_at, name?}`; `ref` is
     a random `art_` name, not a content address. The output is a
     reference a provider step of the same run takes as input (ADR 0096);
   - a new attempt of the step with the same content finds the artifact
     the last attempt wrote, so a stop of flow-control between write and
     report leaves no second artifact.
   - No provider uploaded it, so `provider` is empty: contract migration
     `0012_artifacts_put_by_flow_control.sql` drops `NOT NULL` and adds a
     check that such a row is bound to an execution and to no subscription.
3. **Read only by the run it belongs to.** `artifact.get` (with `ref` as a
   name or as the whole reference `{ref, sha256}`) reads an artifact only if
   - it was put or uploaded for an execution of this run, or
   - for an execution of a run of the same chain: the same first run
     (`origin_run`, ADR 0116). A run continued at its failed step replays
     the put from its record and does not execute it again, so it must read
     the artifact of the earlier attempt. The owner of the other run is
     asked through the execution layer (`run`), never from `flow_exec`;
   - or it was uploaded for the subscription of the run's trigger **and**
     the run's own event names it (`flowartifacts`): the claim-check body of
     the event that started the run.
   Everything else is refused with `artifact_not_of_run`
   (`FLOW-ARTIFACT-NOT-OF-RUN`, `permanent`): a foreign, unknown, expired
   artifact, or one whose content no longer matches its checksum or the
   `sha256` of the reference (AR-21). They are refused alike, so a refusal
   tells nothing about other runs.
4. **Not across subflows or batches.** ADR 0096 knows no passing of
   artifacts between runs, and a child has its own class (ADR 0064). A
   child or a chunk run of a batch reads its own artifacts only; a parent
   does not read the child's. Data goes between them through input and
   output as before.
5. **What goes into the run.** Text and JSON up to `INLINE_MAX` (256 KiB);
   above it `FLOW-ARTIFACT-TOO-LARGE`, binary content
   `FLOW-ARTIFACT-NOT-TEXT`: it is handed to a provider step by reference.
   A read does not mark the artifact referenced and does not extend its
   life (ADR 0096 section 6).
6. **Data class.** What a read gives has the class of the run: it was put by
   the run or its chain (same deployment, same class) or came with the
   run's own event. ADR 0121 counts `artifact.get` of an answering workflow
   with that class (amendment of ADR 0121, fifth step).
7. **The stand-in.** `MemoryArtifacts` keeps blobs per run and refuses a
   foreign or unknown address alike with `artifact_not_of_run`; it knows no
   chain (it has no execution layer).

## Consequences

- **Positive**: `artifact.put` and `artifact.get` work in the deployed
  system; a workflow can keep a large intermediate result out of its step
  outputs and hand it to a provider step; an answering workflow can read
  its own artifacts again.
- **Negative**: a run that waits longer than 24 hours between the put and
  the read is refused (as for uploads, ADR 0096 section 6). The record of a
  read holds up to 256 KiB.
- **Neutral**: the stand-in's unknown address is now `permanent` /
  `artifact_not_of_run` instead of `not_found`.

## Alternatives considered

- **Content addresses as in the stand-in** - rejected: the address proves
  knowledge of the content, not membership of the run.
- **Trust the random `art_` name as a capability** - rejected: a name in a
  log, an output or an event of another run would give its content to any
  run; the owner is checked instead.
- **Every artifact of the trigger's subscription** (the rule of ADR 0096
  for hand-over and `batch@1`) - not taken for `artifact.get`: an upload for
  the subscription may belong to another event and another caller. Only the
  artifacts the run's own event names are its own.
- **Passing artifacts to subflows** - rejected: ADR 0096 does not allow it,
  and the child may have another class.
- **Executing the steps in the worker** - rejected: workers have no
  database (B-04), and flow-ingress grants would have to grow.
- **A table of its own for these artifacts** - rejected: expiry, erasure and
  hand-over to provider steps would have to be built twice.

## Checked against a stand-in

- The steps run through the worker protocol with a remote worker of the
  test rig, on the test database; no started flow-control process. No
  provider takes part, except a provider session in the test that uploads
  for a subscription and an execution.

## Open

- The hand-over to provider steps (ADR 0096) and `batch@1` still accept any
  artifact of the trigger's subscription and do not know the chain of a
  continued run; aligning them with section 3 is a change of their own.
- A read of more than 256 KiB, or of binary content, into the run.

## Verification

- `packages/flow-services/tests/test_run_artifacts.py` (DB): put and read
  in one run through the worker protocol; another run refused with the
  exact address and checksum; erasure with the run; a run continued at its
  failed step reads the artifact of its first attempt, a new run does not;
  repeated put, checksum, unknown, expired and changed artifacts, the
  event's own artifacts, uploads of the run's executions, binary content,
  bounds.
- `packages/flow-interpreter/tests/test_executors.py::test_an_artifact_is_read_only_by_the_run_that_put_it`.
- `packages/flow-release/tests/test_capabilities.py::test_an_artifact_read_in_an_answer_has_the_class_of_its_own_run`.

## References

- ADR 0076, ADR 0080, ADR 0096, ADR 0097, ADR 0116, ADR 0121.
