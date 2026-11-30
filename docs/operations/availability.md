# Availability settings

Settings that keep Flow available under load, lock contention and database
fail-over (ADR 0110). Every setting has a default; the add-on passes the
`PAPAIA_FLOW_*` variable of the same name from its `.env`.

## Time limits of database sessions

| Variable | Default | Meaning |
|---|---|---|
| `FLOW_DB_STATEMENT_TIMEOUT_S` | `60` | `statement_timeout` of every session of a Flow process |
| `FLOW_DB_LOCK_TIMEOUT_S` | `5` | `lock_timeout` of every session; at most the statement limit |
| `FLOW_DB_COMMAND_TIMEOUT_S` | statement limit + 30, at least `90` | client limit of every asyncpg command; must exceed the statement limit, so the server cancels first and the session stays usable |
| `FLOW_DB_MIGRATION_STATEMENT_TIMEOUT_S` | `1800` | statement and lock limit of the migration connection of `flow-control`, which also bounds the wait for another instance's migration |
| `FLOW_DB_MIGRATION_LOCK_TIMEOUT_S` | `5` | `lock_timeout` of each single migration (`SET LOCAL`), so a waiting `ALTER` never queues the application's statements behind it for long |
| `FLOW_DB_MIGRATION_ATTEMPTS` | `5` | attempts per migration; between two attempts the migration waits half to all of 1, 2, 4, … s (at most 30 s), then `flow-control` refuses to start |

A statement that hits a limit fails with SQLSTATE `57014` (statement) or
`55P03` (lock); the loop or request that sent it retries or answers with an
error instead of hanging.

## Several database hosts and reconnect

`FLOW_DSN` may name several hosts, for example
`postgresql://flow_owner:…@db1:5432,db2:5432/flow`. asyncpg tries them in
order. With more than one host and no `target_session_attrs` in the DSN,
Flow adds `target_session_attrs=read-write`, so a new connection lands only
on the primary; after a fail-over the next connection finds the new
primary. An explicit `target_session_attrs` of the operator stays.

| Variable | Default | Meaning |
|---|---|---|
| `FLOW_DB_CONNECT_DEADLINE_S` | `120` | how long a pool and the migration connection retry a refused, unreachable or not yet writable database at start, with jittered backoff from 0.5 s doubling up to 10 s; a refused login is not retried |

The default equals the recovery time objective of size class L (ADR 0110).
Connections that a pool replaces later are opened by asyncpg on the next
`acquire`; the leader lock and the wake-up connection keep their own retry
loops.

## Liveness and readiness

`flow-api` serves `/healthz` and `/readyz` on its REST listener. The
listeners of `flow-control` and `flow-ingress` take client certificates only,
so these two serve both paths on a plain probe listener:

| Variable | Default | Meaning |
|---|---|---|
| `FLOW_PROBE_PORT` | unset (no listener) | port of the probe listener; the add-on sets `8447` |
| `FLOW_PROBE_HOST` | `127.0.0.1` | listen address; loopback is enough for the container's own health check |

`/healthz` answers `200` while the process runs. `/readyz` answers `200`
while the database answers `SELECT 1` within 2 s, else `503`. For
`flow-control` the body names the role, `leader` or `standby`; a standby is
ready, since it takes over the leader lock without a restart. `flow-ingress`
depends on the database only, not on `flow-control`. A draining process
answers `503` with the status `draining`.

## Load shedding of flow-ingress

While the event queue is too deep or its oldest open event too old,
`flow-ingress` answers `POST /provider/v1/events` with `429` and
`Retry-After` after the certificate check and before signature check,
replay lock and transaction touch the database. Providers keep the events
and deliver them again (GW-54). Heartbeats, results of actions, callbacks
and redemptions are never shed. The queue is sampled at most once a second
with one query; a failed sample sheds nothing.

| Variable | Default | Meaning |
|---|---|---|
| `FLOW_INGRESS_MAX_QUEUE_DEPTH` | `100000` | open events of the installation above which deliveries are shed (`reason: queue_depth`) |
| `FLOW_INGRESS_MAX_QUEUE_AGE_S` | `60` | age of the oldest open event above which deliveries are shed (`reason: queue_age`) |
| `FLOW_INGRESS_RETRY_AFTER_S` | `5` | `Retry-After` of a shed delivery, 1 to 60 s |

`flow_ingress_shed_total{reason}` counts shed deliveries.

## Graceful drain

On the first `SIGTERM` (or `SIGINT`) `flow-api` and `flow-ingress` mark
themselves draining: `/readyz` answers `503` with the status `draining`.
After `FLOW_DRAIN_DELAY_S` (default `5`) they stop accepting connections and
finish the requests in flight. `flow-control` marks itself draining and stops
at once, since nothing routes to it by readiness and an early release of the
leader lock shortens the take-over of the standby; its listeners also finish
the requests in flight. Workers stop claiming and let running steps finish
within `FLOW_WORKER_DRAIN_S` (OP-20, unchanged). A second signal stops at
once. The add-on gives `flow-api`, `flow-ingress` and `flow-control` a
`stop_grace_period` of 30 s.

The listeners of these processes leave `SIGTERM` and `SIGINT` to the process:
uvicorn 0.54 would otherwise replace both handlers while it serves and close
its listener on the first signal, before the process could report that it
drains.

## Service level metrics and alerts

Every HTTP entry point counts `flow_http_responses_total{service, code}` by
status code and times successful answers (status below 400) in
`flow_http_success_seconds{service}`, beside the existing
`flow_http_requests_total{service, code_class}` and
`flow_http_request_seconds{service}`.

The availability objective is 99.95 % a month in size class L and 99.9 % in
size class M, never less (ADR 0110). The alerts `FlowErrorBudgetBurnFast`
and `FlowErrorBudgetBurnSlow` burn the budget of 99.95 % for every class,
per entry point (`flow-api`, `flow-ingress`), over two windows each (fast:
14.4× over 1 h and 5 m, 6× over 6 h and 30 m; slow: 3× over 1 d and 2 h, 1×
over 3 d and 6 h). They replace `FlowIngressErrorBudgetBurn`, which used the
budget of 99.5 %.
