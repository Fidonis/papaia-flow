---
adr: 0008
title: Provider contract v1 out of process: CloudEvents, OpenAPI, Standard Webhooks
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - providers
  - contract
supersedes: null
superseded_by: null
---

# 0008. Provider contract v1 out of process: CloudEvents, OpenAPI, Standard Webhooks

## Context

Arbitrary triggers and actions (D6) are delivered by providers outside the Flow process: containers, remote endpoints, edge devices.

## Decision

- Providers talk to Flow only through the provider contract v1 (`v1alpha` until spike (f) passes): event envelope after CloudEvents, interfaces described in OpenAPI, signed deliveries after Standard Webhooks.
- Three delivery modes on the trigger side (push, stream bridge, poll) and request/response actions with idempotency keys.
- Every MCP server can be used as an action provider (ADR 0010).

## Consequences

- **Positive**: open specifications; language-independent providers.
- **Negative**: a network hop per action.

## References

- Specification: E3; AR-33; 0.2a; 1.7; M0 (f)

## Spike result (M0)

Spike (f), [MP-f](../m0/MP-f.md), 2026-11-16: all measured thresholds held in
three runs (exactly one event after ingress abort, restart from the marker for
stream and pull, takeover by a second instance in 8.2 s with stale epoch
rejected, MQTT `id` strategies, backpressure, rate, heartbeat, action
idempotency and `needs_review`, back channel and artifact walk-throughs,
conformance 10/10). The contract needed no delivery mode and no
provider-facing endpoint beyond 1.7. Not shown: signed delivery after Standard
Webhooks and mTLS (omitted in the spike), Fremdbau-Probe. Proposed text changes
to 1.7 are listed in MP-f. Status stays Proposed until those are decided.

## Decision record

Accepted on 2026-11-16 by the client for the draft `v1alpha` used in M1. The contract is not frozen. Amendments taken into the draft from spike (f): heartbeat as long poll on `GET subscriptions`, an explicit lease duration, and heartbeat and lease written by `flow-ingress` (OP-07 is extended accordingly). The third-party build probe (AR-35) remains a precondition for freezing.
