---
adr: 0088
title: Retention purge of run data
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - privacy
  - gdpr
  - operations
supersedes: null
superseded_by: null
---

# ADR 0088: Retention purge of run data

## Context

OP-16 asks for retention after GW-30 to GW-36 within the maximums of P-19.
DS-02 asks for a deletion concept for run data whose deletion runs are
testable and recorded. Until now nothing deleted run data: input, output,
step outputs and the rendered step configurations of every run stayed in
`flow_exec` for ever, and so did the copies in the tables of flow-control
(`batches`, `batch_chunks`, `batch_errors`, `approval_tasks`,
`approval_votes`).

The values:

| Row | Data | Default | Range |
|---|---|---|---|
| GW-30 | Payload of succeeded runs | 7 days | 0 to 30 |
| GW-31 | Payload of failed runs | until settled, at most 30 days | 0 to 90, at most P-19 of the data class |
| GW-32 | Run metadata | 90 days, then aggregated | |
| P-19 | Maximum payload per data class | `public`/`internal` 365, `partner_contact`/`personal` 90, `employee`/`confidential` 60, `special`/`professional_secret` 30 days | |

ADR 0073 added retention classes to a release (`buchungsbeleg`,
`handelsbrief`, `aktenplan`, `custom`). The client accepted them with C5
"after legal review; until then the current defaults stay".

## Decision

1. Three settings of flow-control, refused at start when out of range:
   `FLOW_RUN_PAYLOAD_DAYS` (GW-30, 0 to 30, default 7),
   `FLOW_RUN_FAILED_PAYLOAD_DAYS` (GW-31, 0 to 90, default 30) and
   `FLOW_RUN_METADATA_DAYS` (GW-32, between the payload days and 90,
   default 90). The metadata is never kept longer than 90 days, so an
   installation can only shorten GW-32.
2. The payload of a run is kept for the days of its end state (GW-30 for
   `succeeded`, GW-31 for every other end), capped by P-19 for the data class
   of the run's deployment. A run whose deployment is unknown (a deployment
   removed by hand) gets the strictest cap (30 days).
3. "Until settled" in GW-31 is read as "at most GW-31": a failed run is kept
   for a retry for that time and then erased like any other. After the
   erasure a retry is refused (DS-02: "danach ist Wiederholen ab Schritt
   nicht mehr möglich").
4. With the hourly purge flow-control lists the finished runs whose payload
   is kept and that are older than the shortest period, erases each due run
   (tables of flow-control first, then the engine; the engine's mark
   `erased_at` completes it, so an erasure cut off in between is completed
   next hour) and drops erased runs older than GW-32 from the engine into
   counts per day, workflow and state (`flow_exec.run_daily`), together with
   their rows in `batches`, `approval_tasks` and `subflows`. The engine
   offers this through its interface (`expired_runs`, `erase_run`,
   `drop_runs`); no code outside the engine reads its schema.
5. Each sweep that erased or dropped something writes one governance entry
   `run.retention` with the counts and the settings, never run ids or
   persons. One entry per sweep keeps the chain small; a deletion run is
   recorded as DS-02 asks.
6. A sweep looks at no more than 20,000 runs; the rest follows next hour.
7. The retention classes of a release (C5) do not change these periods
   until the legal review. They are about business records (for example
   eight years for a Buchungsbeleg); run payload is not that record and P-19
   caps it at 365 days in any case. Business records belong in the target
   system (DMS, ERP), not in Flow's run data.
8. A restriction of processing (Art. 18, ADR 0087) does not extend the
   retention: P-19 is a maximum.

## Consequences

- The payload of a run lives at most 30 days (succeeded) or 90 days (failed)
  and never longer than P-19 for its class; metadata at most 90 days.
- Approval evidence (GW-33, ADR 0067), the access log (P-20) and the
  governance chain (P-22) have their own periods and are not touched here.
- Restore: the payload of a run older than its period is erased again by
  the first purge after a restore, because the purge runs when the leader
  starts. Between the restore and that purge the restored payload is
  readable. Closing that gap needs the encryption per run with deletion
  keys outside the backup (DS-02, OP-110), which is not built yet; until
  then GW-35 bounds the backups (P-27).
- Retention per folder and per workflow (OP-16) is not offered; only the
  installation settings and the cap per data class apply. Per-workflow
  periods follow with the legal review of C5.
- The full scan for due runs uses a partial index on runs whose payload is
  kept; its cost on a large installation is not measured.

## References

- Spec part 2: GW-30 to GW-32, OP-16, OP-94; part 3: DS-02, P-19, P-27
- ADR 0067 (evidence retention), ADR 0073 (retention classes), ADR 0087
  (data-subject requests)
- Review panel C5
