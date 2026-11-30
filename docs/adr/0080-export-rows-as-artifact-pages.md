---
adr: 0080
title: Export rows as artifact pages
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - providers
  - artifacts
  - batch
supersedes: null
superseded_by: null
---

# ADR 0080: Export rows as artifact pages

## Context

`batch@1` (ADR 0078) reads its rows either inline (up to GW-15) or as a list
of artifact references `{ref, sha256, size, media_type}` bound to the run.
No shipped provider produced such a list, so A9 at the GW-16 amount had no
source: `sql` `query` stops at 10,000 rows, and `docs` `csv_read` answers its
rows inline in the step output.

The contract already has the channel for this (AR-62): a provider uploads an
artifact to `POST /provider/v1/artifacts` with a checksum and exactly one
binding (subscription or execution), at most GW-02 (25 MiB) per artifact.

## Decision

1. `sql` `query` and `docs` `csv_read` take `export: true`. The rows are then
   not in the output. They are uploaded as pages instead:
   - each page is JSON lines (`application/x-ndjson`), one object per line;
   - each page is at most GW-02;
   - each page is bound to the call's `execution_id`.
   The output is `pages`, the list of references exactly as `batch@1` reads
   them, plus `row_count` (and `truncated` for `sql`, `columns` for `docs`).
   A workflow writes `items: "${steps.export.output.pages}"`.
2. `sql` reads an export from a server-side portal inside the same READ ONLY
   transaction with the same checks (table range by `EXPLAIN`, statement
   rules, timeout from the deadline). The row limit of an export is GW-16
   (1,000,000) instead of 10,000. Memory stays at one page plus the portal's
   prefetch.
3. A `csv_read` export needs a header row, because a batch row is an object.
4. The page writer is part of the SDK (`papaia_flow_sdk.artifacts`), so any
   provider can hand rows over the same way.
5. The shipped providers upload over the same mTLS and signing as the stream
   bridge (`FLOW_INGRESS_URL` and its settings). Without that channel an
   export fails with `permanent`; everything else works unchanged.
6. A failed upload is `retryable`. Pages uploaded before the failure stay
   unreferenced and expire (AR-62).

### Binding an upload to an execution

An execution id is `<run>:<step>:<attempt>` and can be guessed. Before this
decision `flow-ingress` bound an upload to any execution id a provider named,
and `batch@1` checks only that a page belongs to the run (ADR 0078). Any
registered provider could therefore feed rows into another run's batch.

- At the claim, `flow-control` records in `flow_providers.executions` which
  provider the step goes to, until 60 s after the step's deadline.
- `flow-ingress` binds an upload to an execution only for that provider and
  only within that time; otherwise it answers `unknown_execution`, the same
  answer as for an id that does not exist.
- A later record for another provider does not take an execution over.
- Expired records are deleted with the other contract windows.

### Expiry of unreferenced uploads

Unreferenced uploads expire after 24 hours, as decision B3 sets. The
earlier hour came from spec change 21, which B3 overrides; with it, a batch
that started late could lose its pages.

## Consequences

- A9 has a source at the full amount without a bespoke provider.
- The execution binding is what `batch@1` checks (`<run_id>:` prefix of the
  worker's execution id), so a page of another run is refused.
- Two points belong to the Flow side and are open (see the WP4 report):
  - flow-ingress does not check that the bound execution belongs to the
    uploading provider;
  - pages referenced by a step output are not marked as referenced. They
    expire after `ARTIFACT_UNREFERENCED_TTL_S` (1 hour; decision B3 says 24
    hours) unless the batch has loaded them before that.

### Status of the two open points (WP4, 2026-11-18)

- The binding check is in place: the section "Binding an upload to an
  execution" above and migration `0006_execution_grants.sql` make
  flow-ingress bind an upload only for the provider the step was handed to
  (`test_flow_side.py::test_upload_binds_to_an_execution_only_for_the_provider_it_was_handed_to`).
- The expiry is 24 hours (`ARTIFACT_UNREFERENCED_TTL_S`, decision B3;
  `test_flow_side.py::test_unreferenced_uploads_expire_after_24_hours`).
  ADR 0096 (decision 6) settles the rest. A page that a step output or a
  step input names is deliberately not marked `referenced`, and an artifact
  of the run is handed to a step only after an ownership and checksum check.
  What remains: `batch@1` reads a page by reference without looking at its
  expiry. A batch that reads more than 24 hours after the export fails as
  soon as the purge has deleted a page. A run must then repeat the export.

## Verification

- `packages/flow-sdk/tests/test_artifacts.py`: pages within the limit, in
  order, bound to the execution.
- `packages/flow-providers/tests/test_exports.py`: both providers against
  the Flow stand-in, including the refusals.
- `packages/flow-services/tests/test_export_pages.py` (database): provider →
  flow-ingress on PostgreSQL → `batch@1`. Every row reaches the body once or
  is on the error list.
