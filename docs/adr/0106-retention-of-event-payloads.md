---
adr: 0106
title: Retention of event payloads (GW-34)
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - retention
  - data-protection
  - events
supersedes: null
superseded_by: null
---

# ADR 0106: Retention of event payloads (GW-34)

## Context

GW-34 keeps events for 30 days and undeliverable events for 14 days. OP-94
counts event envelopes among the data outside the run key, whose effective
deletion is retention plus GW-35.

`flow_providers.events.envelope` holds the full event, and that event is
the input of the run it starts. Nothing erased it: not the retention purge
(ADR 0088), not a data-subject erasure (ADR 0087), and not after any
period. Operators could read it through `GET /events/{seq}` for as long as
the row existed. ADR 0097 found this gap.

## Decision

1. **Payload erasure, not row deletion.**
   - The row stays.
   - Its envelope becomes a tombstone: `specversion`, `id`, `source`,
     `type`, `time`, `flowartifacts`, and `flowerased: true`.
   - The tombstone holds no data, no `subject` and no further extensions.
   - Order, deduplication history, the audit of the subscription and the
     artifact holds of ADR 0097 keep working.
2. **With the run.** When ADR 0097 releases an event (every run started
   from it had its payload erased), its payload is erased in the same
   statement. The retention purge and the data-subject erasure therefore
   erase the event as well.
3. **After GW-34 in any case.** The hourly loop of flow-control erases:
   - the payload of every consumed event 30 days after arrival;
   - the payload of a dropped event after 14 days.

   An event that has not been consumed yet keeps its payload, because a run
   still has to start from it. A run keeps its own copy of the input under
   its own retention, so erasing the event does not shorten the run.
4. **No replay without payload.** Replaying an erased event is refused with
   `FLOW-API-CONFLICT`.
5. **Report (OP-94).** `flow-admin retention report` lists each period per
   data class. It also gives the effective deletion: retention plus the
   restore points of GW-35 (`FLOW_RESTORE_POINT_DAYS`, which the core's
   backup sets). The report uses the same rule as the purge.
6. A partial index on `received_at` covers the events whose payload is still
   kept (contract migration 0009), so the hourly erasure scans no history.

## Consequences

- A replay is possible for 30 days. This matches GW-34.
- An artifact reference outlives the payload until ADR 0097 releases the
  artifact. The reference names no content.
- Events erased before this change are caught by the first hourly run
  after the update.

## Verification

- `packages/flow-services/tests/test_artifact_erasure.py::test_event_payloads_end_with_their_run_and_after_gw_34`
  (DB).
- `packages/flow-services/tests/test_retention_report.py`.
