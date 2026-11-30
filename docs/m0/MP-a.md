# MP-a: queue and engine on PostgreSQL (spike a)

Status: measured 2026-11-15/16 (substitute runs, see "Deviations").
Code: [`spikes/a-queue/`](../../spikes/a-queue/README.md). Raw data:
[`raw/a/`](raw/a/).

## Hypothesis and question (part 5.3 a, frozen)

An own queue on PostgreSQL 18 with `FOR UPDATE SKIP LOCKED`, lease, heartbeat
and fencing (OP-08, GW-20), assignment only in `flow-control`, workers without
database access (OP-13), survives hard kills, freezing, the loss of
`flow-control` and a rolling upgrade without a lost run and without a double
effect. Does the design hold the criterion of OP-43, and does asyncpg carry
`LISTEN/NOTIFY` and advisory locks (AR-50)?

## Setup

| Item | Value |
|---|---|
| Host | macOS 26.3 arm64, Docker Desktop 29.2.1, Docker VM 16 vCPU / 31 GB, linux/arm64. **Not the reference VM of G0-4** (11 vCPU / 17 GB) |
| Database | `postgres:18.3`, server-side TCP keepalives 5/2/3 s |
| Services | `flow-control` x2 (active/passive, advisory lock 4242 on a dedicated connection, epoch fencing), `flow-worker` x2 (32 slots each, HTTP only, no route to the database network), sink (SQLite WAL, `synchronous=FULL`, commits before answering) |
| Networks | `data` (db, control), `exec` (internal; control, workers), `out` (workers, sink). `data` is not `internal` because the harness reads the database through a published port on 127.0.0.1 |
| Load generator | `harness/run.py`, stands in for `flow-ingress` (inserts runs through `enqueue_run`) |
| Runtime | Python 3.12, uv 0.11.28, asyncpg 0.32.0, aiohttp 3.14.5 |
| Lease / heartbeat | 30 s / 10 s; reaper every 1 s; fallback poll 1 s |

Effect classes: each disturbance run mixes `safe`, `idempotent` (sink key
`run/step/0`) and `at_most_once` steps, plus `wait` steps. `at_most_once`
steps announce `/start` before the call; `flow-control` writes the attempt
marker (AR-13) only while lease and epoch are valid.

## Reproduce

```bash
cd spikes/a-queue
uv sync --locked
docker build -t flowspike:1 --build-arg FLOW_VERSION=1 .
docker build -t flowspike:2 --build-arg FLOW_VERSION=2 .
MODEL_SEQUENCES=10000   uv run --locked pytest -q tests/test_model.py
MODEL_SEQUENCES=1000000 uv run --locked pytest -q tests/test_model.py
uv run --locked python harness/run.py disturb --label 1   # also --label 2, 3
uv run --locked python harness/run.py failover
uv run --locked python harness/run.py failover --no-standby
uv run --locked python harness/run.py upgrade
uv run --locked python harness/run.py nonotify --minutes 2
uv run --locked python harness/run.py waiting --n 100000 --spread 900
uv run --locked python harness/run.py throughput --minutes 15
uv run --locked python harness/run.py throughput --minutes 15 --open-txn
uv run --locked python harness/run.py notifylock
uv run --locked python harness/run.py workerkill
docker compose -p flow-spike-a down -v
```

Fault plan of `disturb` (1,000 runs over 300 s): SIGKILL worker-1 at 15 s,
SIGKILL leader at 35 s, `docker pause` worker-2 for 45 s at 55 s, network cut
worker-1 for 40 s at 110 s, SIGKILL sink at 160 s, SIGKILL database at 180 s,
SIGKILL standby at 200 s, network cut leader for 30 s at 220 s, SIGKILL
worker-2 at 270 s; every killed process is restarted.

## Results against the thresholds

| Measure | Threshold | Measured | Met | Raw data |
|---|---|---|---|---|
| Lost runs / lost events (1,000 runs per night) | 0 | 0 / 0 in 3 consecutive disturbance runs (3,000 runs); 0 in all other scenarios | yes (substitute for 3 nightly runs) | `disturb-{1,2,3}.json` |
| Double effect `idempotent` / `at_most_once` | 0; every unclear case in `needs_review` | 0 / 0 in all runs; unclear cases in `needs_review` (1, 2, 1) | yes | `disturb-*.json` |
| Result of a frozen worker after lease expiry | rejected; lease 30 s, heartbeat 10 s | paused 45 s: 3, 4, 5 results answered `409 fenced`, steps re-run elsewhere | yes | `disturb-*-logs.txt` |
| Restart of repeatable steps | ≤ 60 s | `workerkill`: 93 steps, p50 34.0 s, max 47.0 s; disturbance run 2: max 50.9 s | yes | `workerkill.json`, `disturb-2.json` |
| Wake-up of 100,000 waiting runs; occupied worker slots | ≤ 5 s; 0 | slots 0 before first due time; latency p50 0.48 s, p95 4.46 s, p99 6.58 s, max 8.97 s at about 111 wake-ups/s | slots yes; latency p95 yes, max no | `waiting-100000.json` |
| Trigger to start p95; poll without wake-up | ≤ 2 s; ≤ 1 s | with `LISTEN`: p95 0.005 s (max 1.04 s); without: p95 0.97 s, max 1.08 s | yes (p95) | `throughput-15min.json`, `nonotify.json` |
| Leader takeover, double firings | ≤ 30 s; 0 | 0.88 s after SIGKILL, 11.46 s after network cut, 5.4 s in disturbance runs; 0 duplicate schedule ticks | yes | `failover-standby.json`, `disturb-*.json` |
| Loss of the active `flow-control` with standby | assignment resumes ≤ 30 s; no lost run; no extra `needs_review` for `safe`/`idempotent` | resumed after 1.05 s (kill) and 11.4 s (network cut); 4,800 runs, 0 lost, 0 `needs_review` | yes | `failover-standby.json` |
| Loss of `flow-control` without standby | running steps end or expire by lease; after restart no lost run, no double effect; standstill measured | restart after 10 s (by plan), assignment resumed 0.57 s later, standstill 11.0 s; 4,800 runs, 0 lost, 0 double | yes (NF-16 target 90 s) | `failover-no-standby.json` |
| Upgrade with waiting runs | `needs_review` = 0, interruption ≤ 2 min, all continue | `needs_review` 0; longest assignment gap 5.3 s; 300 waiting v1 runs continued under v2; 3,300 runs succeeded | yes | `upgrade.json` |
| Throughput over 15 min (indicative) | 40 steps/s, queue age ≤ 30 s, table does not grow | 40.03 steps/s (min 10 s window 34.2); queue age max 0.001 s; table 0.47 to 0.65 MB without trend | yes | `throughput-15min.json` |
| Same, with a transaction held open for 15 min | as above | 39.92 steps/s, queue age max 0.004 s; table grows linearly 0.86 to 11.1 MB, 69,000 dead rows | table: no | `throughput-15min-opentxn.json` |
| `needs_review` cases | at most as many as kills that hit an `at_most_once` step | 1 ≤ 1, 2 ≤ 2, 1 ≤ 1 | yes (design 2) | `disturb-*.json` |
| Model test (AR-26) | no counterexample | 10,000 and 1,000,000 random sequences, seed 20261115, no counterexample | yes | `model-10000.txt`, `model-1000000.txt` |
| Three nightly runs in a row on the reference VM | durability thresholds held | not run | not demonstrated | — |

## AR-50: asyncpg

- Leader advisory lock on a dedicated connection: every takeover above worked;
  after a network cut the server dropped the session through TCP keepalives
  and the standby took the lock after 11.5 s.
- `LISTEN` on a dedicated connection: trigger to start p95 0.005 s with
  `LISTEN` against 0.97 s with the fallback poll only.
- No need for psycopg 3 appeared.

## NOTIFY instance lock (PostgreSQL 18.3)

16 concurrent writers, 20 s per mode: plain commit 7,010/s, commit with a
second `SELECT 1` 5,483/s, commit with `pg_notify` 4,412/s. NOTIFY costs about
20 % against the same number of round trips. The measurement does not show
whether the commit-time lock was removed; at the target of 40 steps/s the
cost is irrelevant. The first variant without the round-trip control is kept
as `notifylock-v1.json`.

## Design iterations (findings)

| Design | Result | Raw data |
|---|---|---|
| 0: marker at claim time | 0 lost, 0 double, but `needs_review` 23 vs 26 hits (pilot) and 12 vs 1 hit: claims lost in transit were marked | `design0-*.json` |
| 1: marker by `/start`, release of claims of a vanished client | 7 vs 2 hits: refused connections to a stopped sink ended as `unclear` | `design1-disturb-1.json` |
| 2: outcome `not_sent` for refused connections | 1/1, 2/2, 1/1 | `disturb-*.json` |

The `needs_review` criterion therefore depends on two rules for 1.0: the
attempt marker is written immediately before the call, not at claim time, and
a refused connection (`not_sent`) is not unclear.

## Deviations and open points

- No nightly runs and no reference VM: three consecutive disturbance runs of
  1,000 runs each on the development host replace the three nightly runs.
- The executable model does not contain the outcome `not_sent`; the
  implementation does. To be added before M1.
- The wake-up of 100,000 waiting runs was driven at about 111 wake-ups/s
  (100,000 due times over 900 s), almost three times the throughput target;
  p95 holds 5 s, the tail does not. Not repeated at 40/s.
- An open transaction lets the queue table grow without bound (known failure
  path); throughput did not degrade within 15 min. Countermeasure for M1:
  `idle_in_transaction_session_timeout`, alert on the age of the oldest
  `xmin`.
- In the upgrade, 314 runs kept state format 1 (v2 reads it, no migration
  step); the 300 waiting v1 runs continued.
- Idempotent re-deliveries with the same key happen (up to 30 in
  `workerkill`); the sink counts distinct keys, so no double effect.
- `effects_of_needs_review_steps` = 1 in disturbance run 2: the effect reached
  the sink before the kill; the case is correctly unclear and left to a
  person.
- The `data` network is not `internal` (published host port for the harness).

## Verdict

Go for ADR 0005 and 0006 on the measured design 2, subject to the nightly runs
on the reference VM. ADR 0004: asyncpg carried `LISTEN` and the advisory lock,
no fallback needed.
