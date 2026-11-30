---
adr: 0110
title: Availability target, hardening against stalls and the security profile kritis
status: Proposed
date: 2026-11-19
deciders:
  - WilhelmSebastian
tags:
  - availability
  - operations
  - security
  - database
supersedes: null
superseded_by: null
---

# ADR 0110: Availability target, hardening against stalls and the security profile kritis

## Context

A review of operations named the ways Flow loses availability although no
component is down:

- A session waits without limit behind a lock (for example an `ALTER` of a
  migration or a manual `LOCK TABLE`); claims of workers, requests of the API
  and the leader loop stand still with it.
- A migration that waits for its lock queues every later statement on the
  same table behind it.
- `FLOW_DSN` names one host; after a fail-over of the database the processes
  keep connecting to the old primary or exit at the first refused connection.
- `flow-control` and `flow-ingress` have no readiness: their listeners take
  client certificates only, so the add-on has no health check for them.
- Under load `flow-ingress` keeps opening transactions and counting the
  backlog, which loads the database further.
- On `SIGTERM` a process closes its listener at once; a caller still routed
  to it meets refused connections.
- The service level table names an intake target of 99.5 % a month (99.9 %
  in size class L), weaker than what the owner decided.

The owner decided the availability target: **99.95 % a month in size class
L, with RPO 0 and RTO at most 2 minutes; 99.9 % a month in size class M;
never less.** Separately, installations under the KRITIS regime need a way to
make sure that no setting weakens the transport security or the verification
that Flow otherwise enforces, with one switch for the whole platform.

## Decision

### 1. Time limits of every database session

Every session of a Flow process carries `statement_timeout` (default 60 s,
`FLOW_DB_STATEMENT_TIMEOUT_S`) and `lock_timeout` (default 5 s,
`FLOW_DB_LOCK_TIMEOUT_S`); every asyncpg pool and connection a
`command_timeout` above the statement limit (default statement limit + 30 s,
at least 90 s, `FLOW_DB_COMMAND_TIMEOUT_S`), so the server cancels first and
the session stays usable. The lock limit may not exceed the statement limit;
invalid values refuse the start. The migration connection of `flow-control`
has its own limit (`FLOW_DB_MIGRATION_STATEMENT_TIMEOUT_S`, default 1800 s)
for statements and for the wait on another instance's migration lock.

### 2. Lock limit per migration with bounded retry

Each migration runs with `SET LOCAL lock_timeout`
(`FLOW_DB_MIGRATION_LOCK_TIMEOUT_S`, default 5 s). A migration that does not
get its lock is rolled back and retried after half to all of 1, 2, 4, … s
(at most 30 s, random jitter so instances that started together drift apart),
at most `FLOW_DB_MIGRATION_ATTEMPTS` times (default 5); then `flow-control`
refuses to start and names the migration. The migration lock is released in
every case.

### 3. Several database hosts and reconnect

The pinned asyncpg (0.32.0) tries the hosts of a multi-host DSN in order and
understands `target_session_attrs`. When `FLOW_DSN` names more than one host
and no session attribute, Flow adds `target_session_attrs=read-write`; an
explicit attribute of the operator stays. Pools and the migration connection
retry transient failures (refused, unreachable, starting up, not yet
writable) with jittered, doubling backoff from 0.5 s up to 10 s until
`FLOW_DB_CONNECT_DEADLINE_S` (default 120 s, the RTO of size class L). A
refused login is not retried. The leader lock and the wake-up connection keep
their own retry loops.

### 4. Readiness of flow-control and flow-ingress

Both serve `/healthz` and `/readyz` on a plain probe listener
(`FLOW_PROBE_PORT`, default unset; `FLOW_PROBE_HOST`, default `127.0.0.1`).
`/readyz` answers `200` while the database answers `SELECT 1` within 2 s.
For `flow-control` the body names the role, `leader` or `standby`; a standby
is ready, since it takes over the leader lock without a restart, and it
probes with a connection of its own because its pool does not exist yet.
`flow-ingress` is ready on the database alone, whatever `flow-control` does.
The add-on sets the port to 8447 and calls `/readyz` in the health checks.

### 5. Load shedding of flow-ingress

`flow-ingress` answers `POST /provider/v1/events` with `429` and
`Retry-After` while the open events of the installation exceed
`FLOW_INGRESS_MAX_QUEUE_DEPTH` (default 100,000) or the oldest is older than
`FLOW_INGRESS_MAX_QUEUE_AGE_S` (default 60 s); `Retry-After` is
`FLOW_INGRESS_RETRY_AFTER_S` (default 5 s, 1 to 60 s as GW-54). The check sits
after the certificate check and before signature check, replay lock and
transaction. The queue is sampled at most once a second with one query; a
failed sample sheds nothing. Heartbeats, results of actions, callbacks and
redemptions are never shed: they keep leases alive or lower the load.
`flow_ingress_shed_total{reason}` counts shed deliveries. The rate and
backlog limits per subscription inside the transaction (GW-53, GW-54,
OP-104) stay as they are.

### 6. Graceful drain

The first `SIGTERM` or `SIGINT` marks `flow-api` and `flow-ingress` draining
(`/readyz` answers `503` with the status `draining`); after
`FLOW_DRAIN_DELAY_S` (default 5 s) they stop accepting and finish the
requests in flight. `flow-control` marks itself draining and stops at once:
nothing routes to it by readiness, and an early release of the leader lock
shortens the take-over. A second signal stops at once. The listeners of
these processes no longer take the signal handlers from the process: uvicorn
0.54 replaces `SIGTERM` and `SIGINT` while it serves and closes its listener
on the first signal, before the process could report that it drains. The
drain of workers (OP-20) existed and is unchanged. The add-on gives
`flow-api`, `flow-ingress` and `flow-control` a `stop_grace_period` of 30 s.

### 7. Security profile `kritis`

`FLOW_SECURITY_PROFILE` is `standard` (default) or `kritis`. In the add-on its
value comes from the platform-wide `PAPAIA_SECURITY_PROFILE`
(`${PAPAIA_SECURITY_PROFILE:-standard}`); the core does not declare that
variable yet (proposal CORE-P04). Any other value refuses the start in any
profile, so a typing error never falls back to `standard`. `standard`
changes nothing.

Under `kritis` every service entry point (`flow-control`, `flow-api`,
`flow-ingress`, `flow-worker`, `flow-poller`, `flow-egress`,
`flow-provider-host`) refuses to start while one of these settings holds,
and names every finding at once:

| Setting | Refused | Why it weakens |
|---|---|---|
| `FLOW_CONNECT_ALLOW_PLAINTEXT` | on | credentials to mail and calendar servers without TLS |
| `FLOW_CONNECT_URL` | not `https` | secrets of the connection registry in plain text |
| `FLOW_CONNECT_CLIENT_CERT`, `FLOW_CONNECT_CLIENT_KEY` | missing with an `https` registry | mutual TLS required towards the registry |
| `FLOW_OIDC_ISSUER`, `FLOW_OIDC_JWKS_URL`, `FLOW_OIDC_DISCOVERY_URL`, `FLOW_IDP_TOKEN_URL`, `FLOW_IDP_ADMIN_BASE` | not `https` | plain-HTTP issuer: keys and tokens can be swapped or read |
| `FLOW_CONTROL_URL`, `FLOW_INGRESS_URL`, `FLOW_CALLBACK_BASE`, `FLOW_API_URL` | not `https` | service-to-service traffic without TLS |
| `FLOW_LLM_GATEWAY_URL` | not `https` | prompts and run data to the model gateway in plain text |
| `FLOW_MCP_URL` | not `https` | tool calls of the MCP bridge in plain text |
| `FLOW_OTEL_EXPORTER_OTLP_ENDPOINT` | not `https` | spans in plain text (the exporter already refuses it; listed for completeness) |
| `FLOW_MAIL_ALLOW_PLAINTEXT`, `FLOW_MQTT_ALLOW_PLAINTEXT` | on | development switches for mail, IMAP and MQTT without TLS |
| `FLOW_CONTEXT_MODE` | anything but `enforce` | `log` and `off` stop enforcing Flow's context assertion at an OIDC resource |
| `FLOW_LLM_ACCEPT_STANDIN`, `FLOW_WORKER_STANDINS`, `FLOW_PROVIDER=sql-standin` | on, set, chosen | stand-ins are development tools |
| `FLOW_DSN` | `sslmode` `disable`, `allow` or `prefer` | an explicit choice of no or optional TLS to the database |

The `sql` provider also refuses the connection modes `tls: disable` and
`tls: require` (TLS without a certificate check) under `kritis`; only
`verify-full` passes.

Looked at and not refused, with the reason:

- `FLOW_SIEM_PROXY` (`http://`): a forward proxy for `CONNECT`; TLS runs end
  to end through it (ADR 0098).
- `FLOW_METRICS_PORT` (plain HTTP with a bearer token): on a network shared
  only with Flow's Prometheus (ADR 0081).
- `FLOW_WEBHOOK_PORT` (plain HTTP): behind the TLS proxy with its own host
  name (OP-34); `mtls` hooks have their own listener.
- `FLOW_DSN` without `sslmode`: the add-on's database is reached on an
  internal network only; requiring TLS there needs a server certificate the
  bundle does not issue yet. Open point.
- `FLOW_SUPPORT_MAX_CLASS`, `FLOW_BOOTSTRAP_ADMIN`: guarded by their own
  decisions (ADR 0042, emergency access), not a weakening switch.

The add-on's own defaults pass `kritis` unchanged.

### 8. Service level metrics and burn-rate alerts

Every HTTP entry point counts `flow_http_responses_total{service, code}` by
status code and times successful answers (status below 400) in
`flow_http_success_seconds{service}`. Recording rules give the 5xx ratio per
entry point (`flow-api`, `flow-ingress`) over 5 m, 30 m, 1 h, 2 h, 6 h, 1 d
and 3 d. Two alerts burn the budget of 99.95 % a month (0.0005) per entry
point: `FlowErrorBudgetBurnFast` (critical; 14.4 times over 1 h and 5 m, or
6 times over 6 h and 30 m) and `FlowErrorBudgetBurnSlow` (warning; 3 times
over 1 d and 2 h, or once over 3 d and 6 h). The budget of 99.95 % applies to
size class M as well: an alert there fires earlier than its 99.9 % would
need, never later. `FlowIngressErrorBudgetBurn` (budget of 99.5 %) is
removed. A `429` of the load shedding is no error of the availability SLI.

### 9. Availability target

The service level table reads: availability of the entry points (answers
without 5xx) 99.95 % a month in size class L, RPO 0, RTO at most 2 minutes;
99.9 % a month in size class M; never less. The other targets of ADR 0081
are unchanged.

## Consequences

- **Positive**: a lock or a slow statement costs a bounded time and an error
  instead of a stalled process; migrations no longer block the application
  behind them; after a fail-over every process finds the new primary; the
  add-on checks the readiness of all three server processes; overload of the
  intake is shed before it reaches the database; a stop drains instead of
  cutting; one platform switch hardens every Flow process; the alerts follow
  the owner's minimum.
- **Negative**: a statement that legitimately runs longer than 60 s now fails
  and needs a raised limit or a batched form; the lock limit of 5 s can turn
  rare contention into retries; a stop takes up to `FLOW_DRAIN_DELAY_S`
  longer; `kritis` refuses a plain-HTTP model gateway, which the platform
  hands to its services today, until the gateway is reached over TLS
  (ADR 0111, CORE-P05).
- **Neutral**: the defaults of `standard` keep the behaviour of every switch
  the profile looks at.
- **Evidence**: the time limits, the migration retry and the multi-host DSN
  are checked against the test database (PostgreSQL 18.3), not against a
  real fail-over; the reconnect against a stand-in connect function; the
  load shedding against a stand-in queue and a stand-in app, its sample
  query against the test database; the burn-rate alerts with promtool unit
  tests. No availability, RPO or RTO figure is measured by this change; the
  targets are targets.

## Alternatives considered

- **No server limits, client timeouts only** — the client gives up while the
  statement keeps its locks on the server; the server limit ends both.
- **Session-wide lock limit for migrations** — would also bound the wait for
  the migration lock of another instance, which is expected to be long.
- **Own fail-over logic (a list of DSNs in Flow)** — duplicates what the
  driver already does with `target_session_attrs`.
- **Readiness of flow-control only for the leader** — a standby would be
  restarted or removed from service although it is the instance that takes
  over.
- **Shedding inside the transaction** — the existing backlog limits already
  do that; the point is to answer before the database is touched.
- **`kritis` as a set of separate switches** — an operator could miss one;
  one profile refuses all at once and names each finding.

## References

- ADR 0081 (metrics, traces and SLO rules), ADR 0098 (egress channels),
  ADR 0108 (connection registry), ADR 0109 (wiring)
- `docs/operations/availability.md`, `docs/operations/security-profile.md`,
  `docs/operations/runbooks.md#flowerrorbudgetburn`
- `docs/upstream/core-p04-platform-security-profile.md`
