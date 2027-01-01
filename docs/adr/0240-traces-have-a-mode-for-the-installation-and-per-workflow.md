---
adr: 0240
title: Traces have a mode for the installation and per workflow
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

# ADR 0240: Traces have a mode for the installation and per workflow

> Amends ADR 0098, decision 2, and ADR 0237, decisions 2, 3, 4, 8 and 9.

## Context

With an OTLP endpoint every run is a trace (ADR 0237), and nobody could take a
workflow out of it. The telemetry add-on of the platform knows three modes:
`off`, `quality` (measurements without content) and a temporary `debug`. `off`
promises that a workflow leaves no trace at all.

Spans come from three places. flow-control and the workers keep them in a
queue for some seconds, and so did every provider. A provider reaches neither
the database nor flow-control, so it could not learn that a run was switched
off while its action ran.

## Decision

1. **Two settings, off wins.** The installation and each workflow have a mode,
   `quality` or `off`, in `flow_api.trace_modes`. No row means `quality`. A run is
   traced only while both say `quality`. Nobody sets `debug` here: it is a
   release for a limited time and comes on top of `quality`.
2. **Only with a collector.** Without `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` the
   operations answer 404, the console shows nothing and nothing is stored.
3. **Rights and audit.** flow-admin sets the mode of the installation, flow-admin
   as owner of the folder that of a workflow, like its quotas (ADR 0117). Whoever
   sees the workflow sees its mode. Each change is an entry `trace_mode.set` of
   the governance chain with the scope and the new mode. There is no second
   person: neither mode records content.
4. **One rule in time.** A run may leave something only if no mode that applies
   to it was changed since the run was created. So `off` also ends the
   traces of runs that are going on or wait, and switching back counts for new
   runs only. Saving the mode that is in force already changes nothing.
5. **A run below another one follows it.** The run of a subflow or of a batch is
   off if its own workflow or that of any run above it is off. Otherwise a
   workflow that is off would show in the times of the workflows it starts. The
   run above does not follow the one below: it shows its own step that
   started it, under the name from its own definition.
6. **Asked right before sending.** An exporter asks for the modes of the runs in a
   batch before each request and sends the spans of the runs it gets an answer
   for. flow-control reads the database, a worker asks flow-control
   (`/worker/v1/trace-modes`). No answer, an error or an unknown run means that
   nothing is sent. The modes are also asked when a run is created and when a
   step is handed out, so a run that is off has no trace id and a
   provider gets none.
7. **The switch waits for answers in use.** Asking and sending end together
   after 5 seconds. Switching off is answered once no earlier answer can be in
   use any more, at most 5 seconds later. From then on nothing leaves.
8. **The worker sends the span of a provider's action.** A provider no longer
   sends and gets no setting of the collector: no endpoint, no CA, no secret. The
   worker sends `flow.provider.action`, still as the service `flow-provider`, for
   every action a provider was called for, also over the back channel.
9. **Nothing in that span is a word of the provider.** Workflow, provider and action
   come from flow-control. The outcome comes from the answer, and its error class
   only if the contract names it, else `other`. The SDK answers a call that carries
   a `traceparent` with `flow-action-time`, the start and the end of the action in
   Unix nanoseconds. The worker keeps them within the time it had the call open. If
   they are missing or make no sense, that time itself counts.

## Consequences

- What was sent before the switch stays at the collector.
- A provider with an older SDK, or one of somebody else, has its span with the times
  of the worker. Without the settings of the collector it sends nothing itself.
- A provider on the back channel has a span too, with the times of the worker.
- While flow-control does not answer, workers drop their spans.
- Migration `0060` of flow-api adds one empty table. A backup taken after it goes
  back into this release or a later one.
- The answer names a mode per run, so a temporary release can add its fields at
  the same place, checked right before sending.

## Alternatives considered

- **Mark the runs when switching off.** It writes to every open run, and finished
  runs whose spans still wait would be missed.
- **Let the queues run empty.** What waits would still leave after the switch.
- **Providers send on their own and learn the mode with the call.** An action may run for
  minutes, and the mode can change meanwhile.
- **The workers hand all spans to flow-control.** One sender, but every span
  would take another way through the process that decides about the runs.
- **A subflow with a mode of its own only.** See decision 5.

## References

- ADR 0044, ADR 0064, ADR 0078, ADR 0117, ADR 0237
- OP-29; TEL-04, TEL-10
