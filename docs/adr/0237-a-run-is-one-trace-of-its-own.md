---
adr: 0237
title: A run is one trace of its own, after the trace contract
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

# ADR 0237: A run is one trace of its own, after the trace contract

> Amends ADR 0081, decisions 1 and 5, and ADR 0098, decision 2.

## Context

Flow could send spans of its HTTP requests, steps and provider actions. They
did not say which model answered, how many tokens it used or how a run ended,
and a run took over the trace of the request or event that started it. Two
runs started by one event shared a trace, so nobody could tell them apart. The
run number and the folder were in the spans, and both lead to a person.

A telemetry add-on of the platform now takes traces and names what it accepts
in a contract (version 1): five spans with fixed fields, codes and numbers
only. It refuses a service it does not know and asks for a sign-in.

## Decision

1. **A trace of its own.** The execution layer draws a random trace id and the
   id of the root span when it creates a run, and keeps both in
   `runs.traceparent`. A caller's or an event's `traceparent` is not taken
   over. A run continued at its failed step is a new run with a new trace.
   Every claim carries the trace, so a worker that takes over after a restart
   and a step after a long wait stay in it. Migration `0026` of the engine
   gives runs that have not ended a trace of their own.
2. **Spans.**

   | Span | Sent by | When |
   | --- | --- | --- |
   | `flow.run` | flow-control | after the transaction that ended the run |
   | `flow.step` | worker, or flow-control for a step it executes itself | per attempt, also of a compensation |
   | `chat` | worker, below the step | per model call, so per round of `llm.tools@1` |
   | `execute_tool` | worker, below the step | per call of a tool a model asked for |
   | `flow.provider.action` | provider | inside the provider |

   A step that is itself the call of one action carries the `execute_tool`
   fields and has no span of that name. HTTP requests are no spans any more;
   their metrics stay. What belongs to no run (a delivery of a notification, a
   test run, a test-set run) sends nothing.
3. **Codes from lists.** flow-control knows the definition of a run and hands
   the worker the names its spans may carry: workflow, declared step (without
   iterations) and the tool as it was offered to the model. `error.type` is a
   code of the error catalogue or a class named in `trace_codes.CLASSES`; what
   else a provider writes into its answer becomes the class of the outcome or
   `other`. A value that does not have the form of a code becomes `other`.
4. **Names one person gave.** A workflow in a private folder (ADR 0048,
   decision 3) is named by the one person who reaches it, and nobody else
   approved the name. Its name, its steps and its tools are sent as `other`.
   So are they if the folder cannot be looked up.
5. **Outcomes** follow the table of the contract. Refusals because of the data
   class, a budget or the halt of the platform are `refused`, also for the run
   they end. A compensated run is `failed` or `stopped` by the journal: a hold
   leaves an error at a run that never failed.
6. **Only measurements.** The mode is always `quality` and no content is sent.
   The mode stands in one place (`tracing.MODE`).
7. **Sign-in.** `FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE`
   (`PAPAIA_FLOW_OTLP_SECRET_FILE`) names a file with the secret of Flow. The
   exporter sends it with HTTP Basic as the user `flow`. An endpoint with a
   user or a secret is refused at the start, because the HTTP client logs
   addresses. Empty: no sign-in.
8. **Nothing waits.** Finished spans join a bounded queue and are sent in the
   background. flow-control reads how a run ended in the background too. A
   collector that is away, refuses or is full loses the batch. Without an
   endpoint flow-control records nothing and a claim has no new field.

The schema and the reference rule of the contract lie unchanged, apart from
neutral names in three fields without a rule, in
`packages/flow-contract-core/tests/`, and the tests check every exported trace
against both.

## Consequences

- A run shows its steps, models, tokens, tools and outcome in one trace.
- The link to the caller is gone: a trace no longer starts at the request or
  the event. The correlation id (ADR 0132) still connects them inside Flow.
- The trace id stays on the page of the run, for those who may open it. A trace
  is therefore pseudonymous, not anonymous.
- Every process and provider shares the one secret of Flow. Whoever holds it can
  send any span of Flow; it opens nothing else.
- Traces are no evidence. A process that dies loses the spans of its last
  seconds, and a worker that dies never sends the attempt it was in.
- Not covered: providers on the back channel get no trace, so their action has
  no span of its own (the step has). Approvals and waiting times are not
  spans. A call the walk refuses before it is made (a tool that was not
  offered, arguments that do not fit, a call not approved) is none either.

## Alternatives considered

- **Keep the caller's trace and link the runs to it.** The contract allows no
  links, and the id of a caller is not Flow's to judge.
- **Let the worker send the root span.** A run can end without a worker: by a
  cancellation, a deadline or a wait that expired.
- **Find ended runs by polling the database.** It would need a position that
  survives a restart, for data that may be lost anyway.
- **The secret in the address of the endpoint.** Simpler to set, but it ends up
  in logs and in the environment of every process.

## References

- ADR 0048, ADR 0081, ADR 0098, ADR 0116, ADR 0132, ADR 0192
- OP-28, OP-29, SE-61; TEL-02, TEL-03, TEL-06
