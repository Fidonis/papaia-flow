---
adr: 0245
title: The result of a run is rated without a person
status: Proposed
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - observability
  - privacy
supersedes: null
superseded_by: null
---

# ADR 0245: The result of a run is rated without a person

## Context

A trace shows how a run went, not whether its result was any good. The people who
read the result know. The trace contract of the telemetry add-on takes a rating of
a trace: `up`, `down` or `withdrawn`, the last one counts, and it names nobody. The
receiver cannot tell whether a person was allowed to see the result, and it answers
before the rating is stored for good.

## Decision

1. **Which runs.** A run that succeeded, in which a model step succeeded, and whose
   own trace may still leave something (ADR 0240). A run held for a data subject
   (Art. 18) or erased cannot be rated. A model used only in a subflow belongs to the
   run of the subflow, which has a trace and a page of its own.
2. **Where.** On the page of the run. A task or a form comes before the end of the
   run, so there is no result to rate yet; the form links to the run.
3. **Who.** Every person who sees the run. flow-api checks it, as for the page.
   Service accounts do not rate.
4. **One rating per run.** Everybody who sees the run sees the same one and can change
   it or take it back. The help of the console says so.
5. **No person anywhere.** `flow_api.run_ratings` holds the run and the thumb, not who
   or when. `PUT /runs/{run_id}/rating` needs no idempotency key: the stored request
   would tie the caller to the run, and sending it twice says the same. For the same
   reason the command is not stored and is no entry of the audit.
6. **Passed on by flow-control alone**, to the collector of the traces at
   `/v1/ratings`, with a secret of its own (`FLOW_TRACE_RATINGS_SECRET_FILE`). Workers and
   providers do not have it. Without the secret there are no ratings.
7. **Nothing waits for it.** A rating joins a queue of at most 1000 in memory, of each
   run only the newest. One that fails goes behind the others. After three failures in
   a row there is a pause of 1 second up to 5 minutes. After an hour it is dropped.
8. **Asked right before sending.** Whether the run can still be rated is asked again
   before each request. Asking and sending end together after 5 seconds, as for spans.
   So a rating that waits is dropped when the run was erased or the traces were
   switched off.
9. **The console thanks** and never says that the rating was stored.
10. **The platform halt does not stop it.** A rating starts nothing and holds no content.

## Consequences

- A rating that waits is lost with a restart of flow-control. The page of the run then
  still shows it. Pressing twice sends it again.
- Somebody with access to the access log of a proxy can see who called the address of a
  rating. Flow itself writes no such log.
- After the traces were switched off, a rating can be neither changed nor taken back,
  also once they are on again.
- Erasing a run removes its rating in Flow. Removing it at the receiver comes with the
  deletion of the trace.
- Migration `0062` of flow-api adds one empty table. A backup taken after it goes back
  into this release or a later one.

## Alternatives considered

- **A rating per person.** It needs the person in the table, and the receiver keeps one
  per trace.
- **A queue in the database.** It survives a restart, but the receiver holds ratings in
  memory for an hour as well and may lose them.
- **Whether a run can be rated as a field of `GET /runs/{run_id}`.** The page of a run
  would wait for flow-control.

## References

- ADR 0044, ADR 0087, ADR 0237, ADR 0240, ADR 0241
- TEL-11
