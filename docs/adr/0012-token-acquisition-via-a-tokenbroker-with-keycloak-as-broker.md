---
adr: 0012
title: Token acquisition via a TokenBroker with Keycloak as broker
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
supersedes: null
superseded_by: null
---

# 0012. Token acquisition via a TokenBroker with Keycloak as broker

## Context

Per-step tokens are derived by Keycloak Standard Token Exchange V2 from the subject token held by `flow-control` (SE-09, SE-52, SE-54).

## Decision

- A `TokenBroker` in `flow-control` holds subject tokens (never outside `flow-control`, AR-43) and exchanges them per step for a token with exactly one audience and ≤ 300 s lifetime (P-01).
- Downscoping is enforced by a client policy; Keycloak is the broker in front of the customer IdP.

## Consequences

- **Positive**: standard protocol, auditable in Keycloak.
- **Negative**: revoking a subject token does not revoke exchanged tokens; kill switch and lock act within P-01.

## Spike result (M0)

Measured in spike (b), record [MP-b](../m0/MP-b.md), 2026-11-16, Keycloak
26.7.0. Status stays Proposed.

- **Exchange as decided.** Client `flow` with `private_key_jwt`,
  `fullScopeAllowed=false`, one optional scope per target and
  `standard.token.exchange.enabled`; per step `audience` = `scope` = target.
  2429 exchanged tokens: all 300 s, all exactly one audience. V2 needs every
  target as a client in the realm (bearer-only clients in the spike).
- **Downscoping is configurable.** Executor
  `downscope-assertion-grant-enforcer` under a client policy with condition
  `grant-type` = token exchange rejects a target outside the subject token
  (400 `invalid_scope`); without the policy the escalation succeeds (T-27). The
  condition applies realm-wide, not only to `flow`.
- **Custody holds.** Subject tokens encrypted per run (AES-256-GCM, key only in
  memory) in an `UNLOGGED` table the API role cannot read; 1000 subject tokens:
  0 findings in logs, database dump and worker inputs (AR-43). Foreign client,
  foreign pool and wrong target are rejected (T-04, T-29).
- **New finding: exchanged tokens outlive the subject token.** Keycloak issues
  each exchanged token with the full 300 s regardless of the subject `exp`
  (up to 281 s longer in the spike). P-01 holds, but the bound to the remaining
  lifetime (P-05) is enforced only by `flow-control`. Logout of the person
  stops further exchanges at once; issued tokens stay valid within P-01, as
  this ADR states.
- **Subject token is broad.** It carries `flow` and every target audience the
  chat client requested and is accepted by the targets; it must never leave
  `flow-control`.

## References

- Specification: SE-09, SE-52, SE-54; AR-29, AR-43; P-01; M0 (b)

## Decision record

Accepted on 2026-11-16 by the client. Token exchange V2 in Keycloak met every threshold of spike (b) except P-32, which depends on the identity mode (ADR 0011). P-05 is enforced by `flow-control`, because exchanged tokens outlive the subject token.
