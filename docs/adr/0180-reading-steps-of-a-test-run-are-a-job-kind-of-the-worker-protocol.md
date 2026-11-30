---
adr: 0180
title: Reading steps of a test run are a job kind of the worker protocol
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - security
  - console
  - worker
supersedes: []
superseded_by: null
---

# ADR 0180: Reading steps of a test run are a job kind of the worker protocol

> A test run reads its reading steps in the target under the person and
> simulates every writing step. flow-control never joins a provider network
> and a test run has no run record, so each reading step is the job kind
> `trial_read` (version 1) of the worker protocol: claim, lease, one attempt,
> a grant bound to the test run and the step, and a report with the output
> or the class of the error. flow-api waits for it within the step's timeout.

## Context

A test run must show the real input and output of every reading step under
the person and simulate every writing step (FLO-06-A1, EF-01, modul-flow
3.3). ADR 0179 signs the person in silently and holds the token of the test
run in flow-control; `StepAuth.for_trial` exchanges it per step. Two rules
stay: flow-control never joins a provider network, and a worker calls a
provider only for a claimed step with a lease, an attempt mark and an
execution grant per `run_id`. A test run has no run record and no `run_id`,
so its reads cannot be run steps. They must also never open a run step, and
a grant of a run step must never open them.

## Decision

1. **Job kind `trial_read`, version 1.** `/worker/v1/trials/claim`, `mark`,
   `heartbeat` and `report`. A claim carries `kind`, `version`, `effect:
   read`, the step call (type, rendered configuration, execution id
   `trial:<read>:<step>`, attempt 1), the target, the token for exactly the
   step's audience and the context assertion with `ty_mode: test`, and a
   grant (`proof`) bound to the read, the step and the worker. The lease
   ends at the earlier of 30 s (GW-20) from the claim or heartbeat and the
   deadline. A lease that ends before the mark hands the read out again with a new
   grant; the old one is spent. After the mark the read has its one
   attempt: a lost lease ends it with `lease_lost`. flow-control takes an
   output only for a marked read (`409 not_marked`); a refusal without a
   call such as `trial_write` needs no mark. The grant is no lease
   proof and opens no run step; a lease proof opens no `trials/*` call.
2. **Only reads are queued.** flow-api sends `trial_read` (an unstored
   command) for a reading step only. flow-control checks the person against
   the custody of the test run, the step's identity (the person reads only
   as themselves, a service only as a declared account of the caller's
   rights of use, FLO-27-A5), the MCP approval, the
   provider's effect of the action (`read`, else `FLOW-TRIAL-WRITE-REFUSED`),
   a direct synchronous target and the link rules (ADR 0115). Writing,
   sending and deleting steps are never queued; they show "Würde senden: …"
   from the simulated input.
   The test run of the definition text of the editor needs only the right
   to edit a draft, so the right of use of a service account is checked
   before a service step is read, as for a draft and a release: flow-api
   queues no read of a service step whose account is not among the
   caller's declared rights of use (the step is red with
   `FLOW-TRIAL-READ-REFUSED`, class `identity`, and nothing is exchanged),
   and sends those rights with `trial_read`; flow-control refuses a service
   identity outside them. The trial id itself is no right: the API takes it
   from any test-run call of a person, and flow-control's custody of the
   token (holder equals caller) is the control.
3. **Three refusals of a write.** The worker refuses a claim whose kind,
   version, effect, reach or action is not a direct read and reports
   `trial_write` without a call. The provider SDK answers a call whose
   execution id or verified context assertion marks a test run only for an
   action the manifest declares as `read`; any other is `forbidden` before a
   handler runs.
4. **The wait in flow-api.** flow-api waits with `trial_read_wait` (long
   poll, at most 25 s per call, below the command timeout) until the step's
   timeout, at most the rest of the token's life, plus 2 s. A timeout is
   `FLOW-TRIAL-READ-TIMEOUT`, a refused exchange `FLOW-TRIAL-READ-REFUSED`,
   an error of the target `FLOW-TRIAL-READ-FAILED` (`FLOW-TARGET-FORBIDDEN`
   for `forbidden`) with its class only; the step is red with a plain
   sentence and the steps after it are "Nicht erreicht" (FLO-06-A2). An
   output above 256 KiB is no output. The output is shaped by the person's
   data class as their own run would be (SE-55).
5. **Marked as a test run.** The result keeps `mode: test`; each read step
   says `read: true`. The chain entry `workflow.test_run` counts the reads
   (`reads`); no run, no deployment and no version count is touched
   (FLO-06-A3).
6. **Audit.** Each exchange is one entry `workflow.test_run_exchange` of the
   governance chain (`mode: test`) and, in the stack, one `papaia.audit/1`
   row `delegation_redeemed` with the module as writer (`flow/control`),
   `catalog_id` `flow.trial`, the audience, the time and the correlation id of the start
   (PLT-58-A7, "In meinem Namen"); a refused exchange is `denied` with
   `FLOW-TRIAL-READ-REFUSED`. No token, input or output is in the job, the
   report, a log or a row.
7. **Memory only.** Reads live in flow-control's memory beside the token,
   at most 256 open; a restart of flow-control ends the test run.

## Rejected

- **flow-control calls the provider.** It would join every provider
  network.
- **A run record for each test run.** A test run would appear as a run of
  the version and count for it (FLO-06-A3).
- **Reusing the lease proof of a run step.** A grant of a test run could
  then open a run step, or the other way round.
- **Reading from samples only.** EF-01 asks for real data of the person.

## Consequences

- A worker that meets an older flow-control (404 for `trials/claim`) stops
  asking for reads of test runs.
- A test run waits at most the step's timeout per reading step; a page
  stays open that long.
- The browser test of the console runs the job kind against a stand-in
  target; the joint test on a running stack proves it with the core's
  identity provider.

## Open

- Joint proof on a running stack (FLO-06-A1 with K1).
