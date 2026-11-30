---
adr: 0031
title: Flow side of the provider contract v1alpha on PostgreSQL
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

WP7 builds the provider contract `v1alpha` (ADR 0008, ADR 0009) as product
code. Spike (f) showed the mechanics (MP-f); its decision record added the
heartbeat as long poll on `GET subscriptions`, an explicit lease duration and
heartbeat and lease written by `flow-ingress`. The services of WP8 do not exist
yet, so the Flow side is built as a library that the services will host.

## Decision

- Package `packages/flow-contract` (`papaia_flow_contract`):
  - `documents/`: OpenAPI 3.1 descriptions of both sides
    (`flow-side.v1alpha.yaml`, `provider-side.v1alpha.yaml`) and JSON Schemas
    of the manifest and the event envelope. The endpoint lists of part 1.7 are
    closed and tested. A subscription in the listing and a poll request carry
    the `source` its events must use.
  - `spec`, `limits`: validators and the contract parameters (GW-26, GW-50 to
    GW-58). Providers may import only these two modules (AR-51).
  - `ingress`: the Flow side on PostgreSQL in the schema `flow_providers`.
    A delivery is one transaction: lock the subscription, check provider state
    and kill switch (OP-100, `403`), check the epoch (AR-63, `stale_lease`),
    validate every envelope, deduplicate on (`source`, `id`) within GW-26,
    check the token bucket (GW-53) and the backlog with the overflow rule of
    the subscription (GW-54, OP-104), insert the accepted events and store the
    marker (AR-54). The answer per event comes after the commit (AR-53).
    `Retry-After` is the time until the bucket holds the batch, or the excess
    backlog at the subscription's rate, within 1 to 60 s.
  - Heartbeat: every `GET subscriptions` counts on arrival, clears
    `disturbed` and renews the instance's leases by 20 s. The call waits at
    most 15 s for a change of the revision; the marker is not part of the
    revision.
  - `registry`: manifests (validated, digest), bindings of workflow triggers
    to provider triggers, the lease assignment loop (instances without a
    heartbeat for 3 × 15 s are disturbed; an expired lease goes to the live
    instance with the fewest leases with the epoch raised by one), poll claims
    for `pull` (each claim raises the epoch, so only the latest job stores
    events and marker) and the expiry of unreferenced artifacts and old
    deduplication keys.
  - `consumer`: one run per accepted event. The run start carries the event's
    sequence number; engine migration 0004 makes it unique, so a consumer that
    crashed after the start finds the first run. The overlap rule of a
    subscription (`allow`, `queue`, `skip`) maps to a concurrency key per
    subscription; a skipped event is audited.
  - `poller`: pull jobs in pages of GW-57, delivered in batches of GW-52 with
    the marker on the last batch only.
  - `roles`: the privileges of the `flow-ingress` database user (OP-07 as
    extended by ADR 0008): insert events, write markers, heartbeat and lease
    renewal, token bucket and drop counter, artifacts, audit rows. Assignment,
    binding, consuming and deleting stay with `flow-control`. The kill switch
    is read through `papaia_flow_engine.switches`, so the engine's tables stay
    private (AR-03).
  - `app`: HTTP binding of the Flow side with Starlette. Back channel and
    callbacks answer `501` until WP8.
- Artifacts (AR-62) are stored as `bytea` up to GW-02. Fetch tokens are HMAC
  signed, bound to artifact and execution, and live 5 minutes. Unreferenced
  uploads expire after one hour (spec change 21).
- Session tokens are random; only their SHA-256 is stored. A new session of
  the same instance ends the old one.
- Dependencies (policy 4.7, licences checked at the source, see
  `THIRD_PARTY_LICENSES.md`): `starlette` for the HTTP binding of both sides,
  `httpx` for the pull jobs, the provider toolkit and the conformance tool,
  `uvicorn` to serve a shipped provider as a process. All BSD-3-Clause.

## Not in this change

- mTLS and signed delivery (SE-91) are required for 1.0. They are terminated
  in front of the application by the deployment of `flow-ingress` and
  `flow-edge` (WP8). Until then the Flow side may only be reachable on the
  internal network; the session token alone is not the transport protection
  the specification asks for.
- The per-provider limit of 50 events/s (GW-53) is enforced as the upper bound
  of a subscription's rate, not as an aggregate bucket over all subscriptions
  of a provider.
- Back channel, callbacks and asynchronous actions (AR-61, `async` level of
  AR-60) follow with the action path of WP8.

## Consequences

- **Positive**: the contract rules are enforced in one transaction per
  delivery; the documents are tested against the code.
- **Negative**: deduplication keys and the backlog count are queries on the
  event tables; their cost under load is measured in WP10.

## References

- Specification: 1.7; AR-33, AR-51 to AR-57, AR-59, AR-62 to AR-64, OP-06,
  OP-07, OP-100, OP-104, OP-105, GW-26, GW-50 to GW-58
- ADR 0008, ADR 0009, ADR 0027; MP-f

## Decision record (2026-11-16)

Licence of the contract documents (AR-33, spec change 24): MIT. The decision
list of the client (licence MIT) takes precedence over the specification.
Spec changes 21, 22, 23 and 25 accepted as proposed.

