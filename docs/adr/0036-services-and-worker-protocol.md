---
adr: 0036
title: Service split and the worker protocol
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - services
  - workers
  - security
supersedes: null
superseded_by: null
---

## Context

Part 2.3 splits Flow into `flow-control`, `flow-api`, `flow-ingress`,
workers in pools and `flow-egress` (ADR 0021). OP-13 requires mTLS between
workers and `flow-control` from the start, pools with their own identity and
step filter; B-04 forbids a database connection in workers; AR-28 asks for a
single leader; OP-20 and B-07 for a planned stop without `needs_review`.
ADR 0012 gives every provider call a token with exactly one audience.

## Decision

- Package `packages/flow-services` with the processes `flow-control`,
  `flow-ingress`, `flow-worker`, `flow-egress`, `flow-doctor` and `flow-pki`.
  `flow-api` comes with WP9.
- Worker protocol: `POST /worker/v1/<call>` with JSON over mTLS; the listener
  trusts only the worker intermediate. Worker name and pool come from the
  certificate (`worker/<pool>/<id>`), never from the request. Calls: claim,
  mark, heartbeat, report, back-channel jobs, callbacks and the compensation
  calls (ADR 0033, ADR 0035).
- Lease proof: each claim carries an HMAC (key of `flow-control`, ≥ 32
  bytes) over the claim and the worker identity. The worker returns it with
  every call; a proof of another worker or a changed proof is refused
  (`invalid_proof`). Fence and lease are still checked by the execution
  layer.
- Audience token (stub of the `TokenBroker`, ADR 0012): ed25519 JWT with
  `aud = provider:<name>`, bound to run, step and fence, expiry at the end of
  the lease and at most 300 s (P-01), never stored. The exchange with
  Keycloak replaces the stub with the identity modes.
- The worker calls a provider over mTLS with its worker certificate and
  checks that the server certificate is the one of the provider of the step
  (SNI and host name `<id>.provider.flow.internal`); the provider listener
  trusts only the worker intermediate (T-67). The pull poller of
  `flow-control` presents a worker certificate of pool `control`.
- Outcomes: a refused connection is `not_sent` (spec change 6); a transport
  error after sending, a timeout, a lost lease or `abort` from the heartbeat
  is `unknown_outcome`; on `abort` the call is cancelled and not waited for.
  An answer `accepted` waits for the callback until the deadline of the step.
- Compensations are rendered one at a time by `flow-control`
  (`CompensationRenderer`); the worker sends the outputs so far and gets the
  next call, so a later compensation step can use an earlier one. In M1
  compensations are called only directly, not over the back channel.
- Planned stop: on SIGTERM the worker stops claiming, waits for its running
  steps up to the drain time (default GW-21 upper bound, 900 s) and exits.
- `flow-control` holds the leader lock; without it the process waits; with a
  lost lock it exits. It runs reaper, wake-up, lease assignment, consumer,
  pull polls and purges every 0.5 s (GW-24).

- Compose (dev profile `flow`): networks `flow-data` (database, control,
  ingress), `flow-workers` (control, workers) and one network per provider
  (internal, gateway mode isolated). Members of a provider network are the
  provider, `flow-egress` and containers with the label
  `de.fidonis.flow.role` `worker`, `ingress` or `control` (pull poller);
  `flow-doctor` accepts exactly these. Workers have neither a DSN nor a
  network with the database. Certificates and keys are created at start by
  `flow-pki-init` into a volume; each service mounts only its own
  directory. Image `deploy/images/flow/Dockerfile` (targets `services` and
  `conformance`, the latter is `papaia-flow-conformance`).

## Consequences

- **Positive**: no listener with a database connection accepts a connection
  without a Flow certificate; a worker cannot act for another worker or
  pool; the worker needs nothing but its certificate and the URL of
  `flow-control`.
- **Negative**: long polls of the back channel and of callbacks hold an HTTP
  request per waiting step; an asynchronous action longer than the step
  deadline (GW-21, at most 15 min) needs a waiting step and is not in M1.

## References

- Specification: OP-13, OP-20, AR-28, AR-57, AR-61, B-04, B-07, B-16, GW-19,
  GW-20, GW-21, GW-24, P-01, T-67
- ADR 0012, ADR 0021, ADR 0027, ADR 0033, ADR 0034, ADR 0035
