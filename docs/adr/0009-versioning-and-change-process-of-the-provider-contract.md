---
adr: 0009
title: Versioning and change process of the provider contract
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - providers
  - governance
supersedes: null
superseded_by: null
---

# 0009. Versioning and change process of the provider contract

## Context

Third parties build providers against the contract; changes must be predictable (GV-24 to GV-26).

## Decision

- The contract is versioned separately from the product (`v1alpha`, `v1`, ...). Within `v1` only additive changes; a provider of the first `v1` release must pass the current `v1` test suite (C4-12).
- The contract is frozen only after spike (f) and the M0 closure (F8).

## Consequences

- **Positive**: stable target for provider authors.
- **Negative**: breaking changes need a new major contract version.

## References

- Specification: AR-59; GV-24 to GV-26; C4-12; M0 (f)

## Spike result (M0)

Spike (f), [MP-f](../m0/MP-f.md), 2026-11-16: the `v1alpha` OpenAPI documents
for both sides were written before the code and carried the spike without a
new endpoint for providers. Before freezing `v1`, 1.7 should absorb the
proposed changes in MP-f (heartbeat defined as the long poll, lease duration,
marker with the last batch of a page, ack per MQTT connection, `Retry-After`
for rate limits, epoch for poll jobs). The conformance tool covers `core` and
`pull`; a `stream` level as a tool and the Fremdbau-Probe are still open, so
the contract is not ready to freeze. Status stays Proposed.

## Decision record

Accepted on 2026-11-16 by the client together with ADR 0008; the change process applies from the draft `v1alpha` on.
