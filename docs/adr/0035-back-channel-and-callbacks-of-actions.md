---
adr: 0035
title: Back channel and callbacks of actions on the Flow side
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - contract
  - workers
supersedes: null
superseded_by: null
---

## Context

AR-61 lets a provider that only connects outwards fetch its action calls
(`GET /provider/v1/actions`, long poll) and answer them
(`POST /provider/v1/actions/{id}/result`). A job waits at most GW-59 (5 min,
up to 24 h) for its fetch, then the step fails with `provider_unavailable`;
if the lease is lost after the fetch, `safe` and `idempotent` jobs are
assigned again and `at_most_once` goes to review. AR-57 and P-29 give
asynchronous actions a callback with a one-time token valid until the
deadline of the step. Until WP7 the three endpoints answered `501`. Workers
have no database connection (B-04), so they reach both through
`flow-control`.

## Decision

- Tables `flow_providers.action_jobs` and `flow_providers.callbacks`
  (contract migration 0002); `PgActions` holds both sides: `enqueue`,
  `wait_job`, `cancel`, `open_callback`, `wait_callback` for `flow-control`
  on behalf of a worker; `fetch`, `answer`, `callback` for the provider side.
- A job is leased to the fetching instance until the deadline of the call.
  It is lost when the deadline passes or the instance is disturbed or closed
  (GW-58). The waiting side then gets `reassign` (`safe`, `idempotent`) or
  `unknown_outcome` (`at_most_once`, so the run goes to `needs_review`);
  a late answer is refused with `stale_lease`. An unfetched job past
  `fetch_by = min(now + GW-59, deadline)` gives `provider_unavailable`.
- A callback token is random, stored as SHA-256 only, usable once, valid
  until the deadline of the step and bound to the provider of the call: the
  provider of the client certificate must match (`wrong_provider`), so
  callbacks need the secured application.
- Whether a provider is reached directly or over the back channel is the
  column `providers.reach` (AR-61: the registry decides).
- `GET /provider/v1/actions` answers `{jobs: [ActionJob]}` with
  `ActionJob = {id, action, call: ActionCall}`: the contract document listed
  bare `ActionCall` items, which carry neither the job id nor the action
  name (spec change 26).
- In M1 the back channel is served by the same application as the rest of
  the Flow side (`flow-ingress`). AR-61 and OP-103 place it at `flow-edge`,
  a receiver without database rights that relays to `flow-ingress`; that
  relay comes with the edge profile (M4). The ingress role gets only the
  column privileges the provider side needs (`roles.ingress_grants`).

## Consequences

- **Positive**: the worker sees one answer type for direct calls, the back
  channel and callbacks; lease loss follows the same repeatability rules as
  a lost step lease.
- **Negative**: long polls of workers and providers hold a database
  connection per poll step; the poll interval is 0.25 s.

## References

- Specification: AR-57, AR-61, GW-58, GW-59, P-29, OP-103, B-04
- ADR 0008, ADR 0031, ADR 0033, ADR 0034
