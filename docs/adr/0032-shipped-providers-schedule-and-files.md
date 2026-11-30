---
adr: 0032
title: Provider toolkit, conformance tool and the shipped providers schedule and files
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - providers
  - contract
supersedes: null
superseded_by: null
---

## Context

AR-19 makes the schedule a shipped trigger provider in the delivery mode
`stream`; FA-36 asks for a `files` provider with a directory trigger and one
action. AR-60 asks for a conformance tool `flow-provider-test` that finds every
built-in violation of a deliberately faulty reference provider. AR-51 requires
that shipped providers use only the contract.

## Decision

- Package `packages/flow-providers` (`papaia_flow_providers`). An architecture
  test allows only the standard library, `httpx`, `starlette`, `uvicorn`, the
  package itself and `papaia_flow_contract.spec`/`.limits` (AR-51).
- Toolkit: `FlowClient` (session, heartbeat long poll, delivery in batches of
  GW-52 with the marker on the last batch, waiting on `429` per
  `Retry-After`, `StaleLeaseError` on `stale_lease`), `Buffer` (GW-56) and
  `provider_app`, which builds the provider side from a manifest and handler
  functions and keeps the rules of AR-57: same answer for a repeated
  idempotency key, a call past its deadline fails with `retryable` before any
  effect, a deadline reached during the call gives `unknown_outcome`, error
  classes only from AR-57, secrets of the connection never in an answer.
- `schedule`:
  - Own five-field cron parser on `zoneinfo`; no further dependency. If day of
    month and day of week are both restricted, either matches.
  - Wall-clock semantics: a local time inside a spring-forward gap fires once,
    at the first instant after the gap; a local time that occurs twice fires
    on its first occurrence.
  - Catch-up rules `skip`, `latest`, `all` (spec change 22). A due time more
    than `grace_s` (default 60 s) late counts as missed; a due time on time
    always fires. `all` fires at most `catch_up_limit` (default 100) missed
    due times, the latest ones.
  - The marker is the last due time handled, fired or skipped (AR-19 says
    "delivered"; spec change 22), so a restart does not decide twice.
  - `business_days_only` uses the work days and holidays of the operating
    calendar, which Flow puts into the subscription configuration.
  - Overlap protection is the subscription's overlap rule in Flow
    (ADR 0031), not a provider feature.
  - Event `id` `<subscription>/<due time UTC>`; at a takeover the new
    instance starts at the marker and deduplication catches the overlap.
- `files`:
  - Trigger `new_file` (`pull`): files of a directory below the root that have
    not changed for `settle_s`, ordered by (mtime, path) after the marker;
    `id` = path with modification time and size (AR-64 rank 1). The provider
    keeps no state; after a hard kill Flow polls again from its marker.
  - Action `write_file` (`idempotent`): temporary file and rename, answer
    recorded under the idempotency key; a repeated call after a crash between
    rename and record finds the same content and writes nothing; paths are
    confined to the root.
- Conformance tool `flow-provider-test` with the levels `core` and `pull`;
  the report carries a digest for `spec.conformance.report_digest`. The
  reference provider `badprovider` has 13 switchable violations; the test
  checks that each is found by its own check.

## Not in this change

- Level `stream` of the conformance tool: heartbeat, takeover between two
  instances and `429` without loss need a Flow side; they run as database
  tests of the shipped providers and of `papaia_flow_contract`, not yet as
  checks of the tool. Level `async` and the back channel follow with WP8.
- The image `papaia-flow-conformance` (OP-106).
- ~~A file that appears with a modification time older than the marker is
  not seen by `new_file`.~~ Fixed in WP8, see the amendment below.

## Consequences

- **Positive**: shipped providers are ordinary contract clients and can be
  checked with the same tool as third-party providers.
- **Negative**: the cron parser is own code; its rules are covered by tests
  for time zones, gaps, repeated hours and calendars.

## References

- Specification: AR-19, AR-51, AR-57, AR-60, AR-64, FA-36, OP-06, GW-52,
  GW-56, GW-57
- ADR 0008, ADR 0031; MP-f

## Amendment (WP8, 2026-11-16)

Decision of the client: `new_file` tracks files by identity, not by an mtime
watermark alone. The trigger orders by (status change time, path); the
status change time is set by the file system on every write, rename and time
change and cannot be set back by a user, so a file copied with an old
modification time is seen. The event `id` is the identity
`<path>@<mtime_ns>:<size>:<inode>`; a replaced file is a new event, a pure
metadata change gives the same id, which Flow drops as a duplicate (GW-26).
The provider stays stateless. Tests:
`test_files.py::test_file_copied_with_an_old_time_is_seen`,
`::test_replaced_file_with_same_name_size_and_time_is_new`.

