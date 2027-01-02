---
adr: 0237
title: With a collector a run is one trace of its own, after the trace contract
status: Proposed
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - observability
  - operations
  - privacy
supersedes: null
superseded_by: null
---

# ADR 0237: With a collector a run is one trace of its own, after the trace contract

> Amends ADR 0081, decisions 1 and 5, and ADR 0098, decision 2.
>
> Amended by ADR 0240 on 2027-01-01: a run can be switched off, and the
> worker sends the span of a provider's action, so providers hold no secret.

> Amended by ADR 0242 on 2027-01-01: in debug, calls hold content.
>
> Amended by ADR 0243 on 2027-01-01: an erased run forgets its trace.

## Context

Flow could send spans of its HTTP requests, steps and provider actions. They
did not say which model answered, how many tokens it used or how a run ended,
and a run took over the trace of the request or event that started it. Two
runs started by one event shared a trace, so nobody could tell them apart. The
run number and the folder were in the spans, and both lead to a person.

A telemetry add-on of the platform now takes traces and names what it accepts
in a contract (version 1): five spans with fixed fields, codes and numbers
only. It refuses a service it does not know and asks for a sign-in. It is
optional: an installation without it must behave as before.

## Decision

1. **Without an endpoint nothing changes.** ADR 0081 holds: a run keeps the
   `traceparent` of its start, every claim carries it, and the worker passes its
   step to the provider.
2. **With an endpoint a run has a trace of its own.** The execution layer draws
   a random trace id and the id of the root span when it creates the run, or at
   the next claim of a run created before, and keeps both in the new column
   `runs.own_trace`. The claim then carries this one. A worker that takes over
   after a restart and a step after a long wait stay in it; a run continued at
   its failed step is a new run with a new trace. The page of the run shows the
   trace id that left Flow.
3. **The trace of a caller or event never leaves Flow.** flow-control marks a
   claim whose trace is the run's own. A worker with an endpoint sends and
   passes on no other trace. Providers send nothing (ADR 0240). So the trace of
   a caller stays inside while the endpoint is set for some processes only, as
   during a restart.
4. **Spans.**

   | Span | Sent by | When |
   | --- | --- | --- |
   | `flow.run` | flow-control | after the transaction that ended the run |
   | `flow.step` | worker, or flow-control for a step it executes itself | per attempt, also of a compensation |
   | `chat` | worker, below the step | per model call, so per round of `llm.tools@1` |
   | `execute_tool` | worker, below the step | per call of a tool a model asked for |
   | `flow.provider.action` | worker, as `flow-provider` (ADR 0240) | per call of a provider's action |

   A step that is itself the call of one action carries the `execute_tool`
   fields and has no span of that name. HTTP requests are no spans any more;
   their metrics stay. What belongs to no run (a delivery of a notification, a
   test run, a test-set run) sends nothing.
5. **Codes from lists.** flow-control knows the definition of a run and hands
   the worker the names its spans may carry: workflow, declared step (without
   iterations), the tool as it was offered to the model, and provider and
   action only if the approved registration of the provider lists the action.
   A model is named only if the installation has a route for it. The worker
   derives no name itself: the target of an `mcp@1` step and the model of a
   step are rendered and can hold data of the run. `error.type` is a code of the error
   catalogue or a class named in `trace_codes.CLASSES`; what else a provider
   writes into its answer becomes the class of the outcome or `other`.
6. **Names one person gave.** A workflow in a folder that at most one person
   and no group reaches, apart from the bindings on `/`, has a name nobody else
   approved. Its name, its steps and its tools are sent as `other`. This is
   wider than a private folder (ADR 0048, decision 3): a folder whose last
   binding was revoked counts too. So does one that cannot be looked up.
7. **Outcomes** follow the table of the contract. A step refused because of the
   data class or a budget, or ended by the halt of the platform, is `refused`.
   So is a run that ends because of the data class or a budget, the token
   budget of a step with tools included. The halt pauses runs and ends none. A
   compensated run is `failed` or `stopped` by the journal: a hold leaves an
   error at a run that never failed.
8. **Only measurements.** The mode is always `quality` and no content is sent.
   The mode stands in one place (`tracing.MODE`).
9. **Sign-in.** `FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE` names a file with the
   secret of Flow. The exporter sends it with HTTP Basic as the user `flow`.
   In the bundle flow-pki-init writes `PAPAIA_FLOW_OTLP_SECRET` into the own
   directory of each service that sends spans, as it does with every secret;
   an empty file says that the collector asks for none. An endpoint with a
   user, a query or a fragment is not used, because the HTTP client logs
   addresses.
10. **Flow never waits for the collector.** Finished spans join a bounded queue
    and are sent in the background, at most 256 in a request. flow-control
    reads how a run ended in the background too. A collector that is away,
    refuses or is full loses the batch. An error while the names of a claim are
    looked up makes them `other`, never a failed claim. An endpoint, a CA or a
    secret file that is missing or unusable switches the export off and is logged
    once, without the value: Flow has to start after the add-on was removed,
    and an installation with an address of the old kind after the upgrade.

The schema and the reference rule of the contract lie unchanged, apart from
neutral names in three fields without a rule, in
`packages/flow-contract-core/tests/`, and the tests check every exported trace
against both.

## Consequences

- A run shows its steps, models, tokens, tools and outcome in one trace.
- For a collector that reads the spans of Flow today this is a breaking change:
  other names and fields, and no link to the trace of the caller. The
  correlation id (ADR 0132) still connects them inside Flow.
- Flow keeps the trace id with the run, and the page of the run shows it to
  those who may open it. A trace is therefore pseudonymous, not anonymous.
- flow-control and the worker share the one secret of Flow.
  Whoever holds it can send any span of Flow. It serves the intake of traces
  only; ratings and deletions get secrets of their own.
- **Backup and restore.** Migration `0026` of the engine only adds an empty
  column. A backup taken after it goes back into this release or a later one,
  not into an earlier one: take a backup before the upgrade. Runs of a restored
  backup keep their own trace. What they do after the restore is sent in the
  same trace again, so a run that had ended meanwhile gets a second root span
  with the same id.
- **Switching off.** A run that got a trace of its own keeps it after the
  endpoint is removed, and its page shows that one. If it ends without an endpoint, its `flow.run` is never sent, and the
  trace at the collector stays without a root.
- **Compensation.** flow-control gives no token for an `mcp@1` step of a
  compensation whose target is outside `allow`. The worker refused the call
  before as well. This holds without an endpoint too.
- The export for a data-subject request holds the trace of its own beside
  the one of the start, if the run has one.
- Traces are no evidence. A process that dies loses the spans of its last
  seconds, and a worker that dies never sends the attempt it was in.
- Not covered: approvals and waiting times are not spans. A call the walk refuses before it is made (a tool that was not
  offered, arguments that do not fit, a call not approved) is none either.

## Alternatives considered

- **Replace the trace of the start for every run.** Simpler, but it changes
  what an installation without the add-on stores, shows and passes on.
- **Keep the caller's trace and link the runs to it.** The contract allows no
  links, and the id of a caller is not Flow's to judge.
- **Let the worker send the root span.** A run can end without a worker: by a
  cancellation, a deadline or a wait that expired.
- **Find ended runs by polling the database.** It would need a position that
  survives a restart, for data that may be lost anyway.
- **The secret in the address of the endpoint, or beside the CA under
  `/certs`.** The first ends up in logs and environments, and other modules
  mount the second.

## References

- ADR 0048, ADR 0081, ADR 0098, ADR 0116, ADR 0132, ADR 0192
- OP-28, OP-29, SE-61; TEL-02, TEL-03, TEL-06
