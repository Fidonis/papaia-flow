# Spike (a): queue and engine on PostgreSQL

Throw-away M0 experiment (specification part 5.3 (a)). Results:
[`docs/m0/MP-a.md`](../../docs/m0/MP-a.md); raw data: `docs/m0/raw/a/`.

## What is built

| Part | File | Notes |
|---|---|---|
| Schema | `flowspike/schema.sql` | hot `queue` table without foreign keys, partial indexes, per-table autovacuum; `journal`; `attempt_marks` (attempt marker before every `at_most_once` call); `leadership` epoch; immutable end states (trigger) |
| `flow-control` | `flowspike/control.py` | active/passive pair; leader advisory lock on a dedicated asyncpg connection; epoch fencing on every write (`SELECT ... FOR SHARE` on the epoch row); assignment with `FOR UPDATE SKIP LOCKED`; lease 30 s; lease reaper; `LISTEN` on a dedicated connection as wake-up plus 1 s fallback poll; schedule timer (exactly-once ticks by unique key); running leases extended once on takeover |
| `flow-worker` | `flowspike/worker.py` | HTTP only, no database route; heartbeat 10 s; `at_most_once` steps announce `/start` (attempt marker written by `flow-control`) before the call; outcome `not_sent` when the target refused the connection; result outbox (buffers until a leader accepts or fences); SIGTERM drain |
| Sink | `flowspike/sink.py` | counts every call, commits before answering, knows no idempotency key (it only records the key sent) |
| State machine model | `flowspike/model.py`, `tests/test_model.py` | executable model of the run states (spec 1.3); random fault sequences with a logged seed |
| Harness | `harness/run.py` | load generator (stand-in for `flow-ingress`), fault injection with the docker CLI, verification against the sink |

Two builds (`flowspike:1`, `flowspike:2`) differ in the stored state format
(`runs.outputs` list vs. object keyed by step) and in the worker protocol
(`outcome/output` vs. `result{status,data}`); v2 reads v1 state and accepts
v1 workers.

## Design iterations

| Design | Change | Reason (raw data) |
|---|---|---|
| 0 | marker written at claim time | `needs_review` exceeded the hits on `at_most_once` steps: claims lost in transit were marked (`design0-disturb-*.json`) |
| 1 | marker written by `/start` right before the call; claims of a vanished long-poll client are released | connection refused by a stopped sink still ended as `unclear` (`design1-disturb-1.json`) |
| 2 | outcome `not_sent` for a refused connection: marker removed, step requeued | current design (`disturb-*.json` and all other scenarios) |

## Reproduce

```bash
cd spikes/a-queue
uv sync --locked
docker build -t flowspike:1 --build-arg FLOW_VERSION=1 .
docker build -t flowspike:2 --build-arg FLOW_VERSION=2 .

uv run pytest -q -s tests                                   # model test, 10,000 sequences
MODEL_SEQUENCES=1000000 uv run pytest -q -s tests           # nightly size
uv run python harness/run.py disturb --label 1              # repeat with --label 2, 3
uv run python harness/run.py waiting --n 100000 --spread 900
uv run python harness/run.py throughput --minutes 15
uv run python harness/run.py throughput --minutes 15 --open-txn
uv run python harness/run.py nonotify --minutes 2
uv run python harness/run.py failover
uv run python harness/run.py failover --no-standby
uv run python harness/run.py upgrade
uv run python harness/run.py notifylock
uv run python harness/run.py workerkill
uv run python harness/run.py down
```

Each scenario writes `docs/m0/raw/a/<scenario>.json` (result and event log)
and `<scenario>-logs.txt` (warnings, leader changes, fenced results).

## Dependencies (runtime of the spike images)

| Package | Version | License (checked in installed metadata) |
|---|---|---|
| asyncpg | 0.32.0 | Apache-2.0 |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 |
| aiosignal | 1.4.0 | Apache-2.0 |
| attrs | 26.1.0 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| idna | 3.20 | BSD-3-Clause |
| multidict | 7.2.1 | Apache-2.0 |
| propcache | 0.5.4 | Apache-2.0 |
| yarl | 1.25.1 | Apache-2.0 |

Dev only: pytest 9.2.0 (MIT) with iniconfig, packaging, pluggy, Pygments.
Images: `postgres:18.3`, `python:3.12-slim` (not shipped).
