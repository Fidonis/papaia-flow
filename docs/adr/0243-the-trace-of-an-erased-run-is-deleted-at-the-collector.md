---
adr: 0243
title: The trace of an erased run is deleted at the collector, twice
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

# ADR 0243: The trace of an erased run is deleted at the collector, twice

> Amends ADR 0087, ADR 0088 and ADR 0237.

## Context

Flow erases a run when a person asks for it, when its period is over, after a restore and by a
command. Its trace stayed at the collector, and in debug it can hold what the run held
(ADR 0242). The run also kept the trace id, which leads back to it. The telemetry
add-on takes deletions by trace id, answers 200 once a trace is gone and asks the module to
send each deletion twice.

## Decision

1. **The database writes the order itself.** A trigger on the runs puts the trace id into
   `flow_exec.trace_deletions` when a run is erased or its row is dropped, in the same
   transaction and whoever does it (migration `0029` of the engine). An erasure never waits
   for the collector and never fails with it. Runs erased before the migration are taken
   over.
2. **What is deleted is `runs.own_trace`,** the trace that left Flow, never that of a caller. A
   run without one has nothing to delete.
3. **Twice.** flow-control sends up to 1,000 ids to `/v1/deletions` until the answer is 200,
   and five minutes later once more in the same way: a batch of spans may have been on its
   way when the collector was killed. Only then the order goes, and the run forgets
   `own_trace` and `traceparent`. That is the third change a finished run takes, besides
   erasure and restriction. Every step stands in the database and outlives a restart; a
   stop cuts off the request. Traces, deletions and ratings have all ended 4 seconds after the
   stop (`tracing.ALL_ENDED_S`).
4. **One trace does not hold up the others.** After any other answer, a timeout or a broken
   connection the ids go behind the others, and after each failure half as many go
   together, down to one. They are tried on for good, at most every five minutes, and never
   forgotten. If the collector cannot be reached or refuses Flow itself (401, 403, 404, 405),
   Flow pauses and the ids keep their place.
5. **Nothing follows.** Once a run is erased no span and no rating of it leaves any more. What was
   on its way is replaced by the collector, which knows the id, and deleted with the second time.
6. **A secret of its own.** `FLOW_TRACE_DELETIONS_SECRET_FILE`, in the bundle
   `PAPAIA_FLOW_DELETIONS_SECRET`, lies in the directory only flow-control mounts. Address and CA
   are those of the traces. Without it the orders wait.
7. **One order of locks.** Who erases or drops a run and who forgets its trace lock the run first and
   the order after it, and a trace is forgotten in a transaction of its own. So the hourly clean-up and
   the sender never wait for each other.
8. **Visible.** `flow_trace_deletions_open` and `flow_trace_deletions_oldest_seconds`, the
   card "Telemetrie" on the settings page for administrators while something is open, one
   log line per outage, one when the number of traces that fail again and again changes, and
   one at a start without a receiver. None names a trace. flow-api may read the number and
   nothing else of the orders (`flow_exec.open_trace_deletions`).

The mode does not matter: what was sent before `off` is deleted as well. An installation that
never had a collector writes no order.

## Consequences

- For some minutes, or as long as the collector is away, the order holds the trace id and the
  number of an erased run. Neither names a person.
- If the collector is given up, the orders wait for good, and its data has to be
  deleted there. A new collector answers 200 to ids it does not know.
- A backup can bring back orders that were done. Sending them again is harmless.
- A backup taken after migration `0029` goes back into this release or a later one.
- Dropping the row of a run that was erased long ago sends nothing again: it has forgotten its trace.

## Alternatives considered

- **Delete at the collector first, then erase.** A collector that is away would stop an erasure a
  person has a right to.
- **Write the order in the service that erases.** There are several, and a new one
  could forget it.
- **Forget the trace id at once and keep it in the order alone.** The page of the run would be
  clean some minutes earlier, but an order that is lost could not be found again.

## References

- ADR 0087, ADR 0088, ADR 0237, ADR 0240, ADR 0242, ADR 0245
- DS-09; TEL-07, TEL-08, TEL-21
