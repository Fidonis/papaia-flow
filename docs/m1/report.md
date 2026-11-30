# M1 report (draft)

Status: for the client, 2026-11-16, at commit `c98a77d` plus this
report. Exit criterion of M1 (1.11): R3 and A5 run internally in continuous
operation; AR-26 green. Plan: `docs/m1/plan.md`; requirement by requirement:
`docs/traceability.md`.

## Result in one paragraph

Everything of M1 that can be proven locally is done. WP1 to WP10 are built
and tested; the reference workflows run end to end on the dev stack: A5
with the new `files/move_file@1` (`make dev-demo-a5`), R3 with
`schedule/cron@1` and the stand-ins of ADR 0041 for `sql/query`, `llm` and
`notify` (`make dev-demo-r3`), next to the file-receipt demo
(`make dev-demo`). AR-26 is green, including 1,000,000 sequences. Fairness
between folders (GW-67) holds locally with a wide margin. Both findings of
the live test are fixed. **Pending:** the exit criterion "R3 and A5 in
continuous operation for 14 days" needs the reference VM of G0-4; the
runbook and the evidence script are ready
(`docs/m1/continuous-operation.md`, `deploy/reference/continuous.sh`).

## Tests

| Suite | Command | Result |
|---|---|---|
| Lint, types, wording, licences, error catalogue | `make lint` | green |
| Unit and static tests | `make test` | 688 passed, 185 skipped (need the database) |
| Database tests | `make test-db` | 487 passed, coverage 95.75 % (minimum 90 %) |
| Live end to end on the dev stack | `make dev-demo` | run `succeeded` 17 s after start |
| A5 on the dev stack | `make dev-demo-a5` | run `succeeded`, file moved, one attempt |
| R3 on the dev stack (stand-ins) | `make dev-demo-r3` | due time 12:02 UTC `succeeded`, three steps |
| Evidence script, dry run on the dev stack | `deploy/reference/continuous.sh start`, `collect` | runs, empty window `PASS` (no load yet; not a result) |

## Measurements

All on one machine: Apple M3 Max (16 cores), macOS 26.3, PostgreSQL 18.3
of `deploy/compose/test` in Docker. Raw data under `docs/m1/raw/`, scripts
under `docs/m1/bench/`.

### AR-26: executable state model

| Run | Sequences | Seed | Result | Duration | Source |
|---|---|---|---|---|---|
| CI (`make test`) | 10,000 | printed per run | passed | within `make test` | `packages/flow-model/tests/test_property.py` |
| nightly (`make test-model-nightly`) | 1,000,000 | 1118972576 | passed | 191 s | `docs/m1/raw/ar26-nightly.txt` |

The execution layer conforms to the model in `make test-db`
(`packages/flow-engine/tests/test_conformance.py`).

### GW-67 / AR-18: fairness between folders

Folder A holds a backlog of 12,000 one-step runs over 8 workflows; folder B
starts one run every 2 s. 4 simulated workers with the claim loop of
`flow-worker` (20 slots each, GW-19), 1 s per step. Wait of a B run: end of
enqueue to claim. Baseline: same without A. 120 s per phase.

```sh
make test-db-up
export FLOW_TEST_DSN="$(deploy/compose/test/make-env.sh)"
uv run --locked python docs/m1/bench/fairness.py --workers 4 --phase 120 --batch 12000 \
  > docs/m1/raw/gw67-fairness-run1.json
make test-db-down
```

| Run | Throughput under load | A not finished at end | B p95 baseline | B p95 under load | Extra wait p95 | Max per worker | Source |
|---|---|---|---|---|---|---|---|
| 1 | 46.1 steps/s | 4,020 | 0.37 s | 1.02 s | **0.64 s** | 20 | `raw/gw67-fairness-run1.json` |
| 2 | 37.8 steps/s | 5,899 | 0.77 s | 1.75 s | **0.99 s** | 20 | `raw/gw67-fairness-run2.json` |
| 3 | 37.1 steps/s | 6,060 | 0.78 s | 1.73 s | **0.96 s** | 20 | `raw/gw67-fairness-run3.json` |

GW-67 (p95 ≤ 5 s) holds in all three runs; GW-19 (20 per worker) was never
exceeded; every B run was claimed; folder A kept a backlog to the end of
every load phase. Throughput was at the load of GW-40 (37–46 steps/s). The
workers are simulated against the execution layer; the HTTP hop of the
worker protocol is not part of the measurement.

### Replay cost of long runs (ADR 0030)

The interpreter rebuilds a run by walking the definition over every recorded
step on each decision. One run of `for@1` over N items with one effect step
per item; no database.

```sh
uv run --locked python docs/m1/bench/replay.py --items 10000 > docs/m1/raw/replay-for-10000.json
```

| Items (GW-15) | Decisions | Last decision | Worst decision | Planning time of the whole run | Source |
|---|---|---|---|---|---|
| 1,000 | 1,001 | 0.9 ms | 2.6 ms | 1.1 s | `raw/replay-for-1000.json` |
| 2,500 | 2,501 | 2.1 ms | 3.3 ms | 5.7 s | `raw/replay-for-2500.json` |
| 5,000 | 5,001 | 4.2 ms | 20.4 ms | 22.5 s | `raw/replay-for-5000.json` |
| 10,000 | 10,001 | 8.2 ms | 55.3 ms | 94.9 s | `raw/replay-for-10000.json` |

The cost of one decision grows linearly with the history, the whole run
quadratically. At the limit of GW-15 (10,000 items) a decision costs about
8 ms; that is acceptable next to a step of a provider, but it is planning
time on the leader. Not measured, only extrapolated, so not a result:
GW-18 (50,000 step executions per run) would cost about 40 ms per decision.
Recommendation for M2: a checkpoint of the interpreter position per run (the
replay then starts at the last checkpoint), with a benchmark gate in CI.

## Not provable locally

| What | Why | Needed |
|---|---|---|
| Continuous operation of R3 and A5, 14 days, 0 lost runs, 0 duplicate effects, `needs_review` within bounds | needs the reference VM and calendar time | reference VM of G0-4, start date; runbook `docs/m1/continuous-operation.md` |
| Restart of daemon and host during operation (WP8) | needs the reference VM | days 5 and 9 of the runbook |
| B-09 / NF-02 (GW-40 over 60 minutes, load up to failure) | needs the reference hardware; the local fairness runs only show that 40 steps/s are reachable | reference VM |

## Decisions of the client applied (2026-11-16)

1. **A5:** `files/move_file@1` added (idempotent per key, test first,
   conformance level `core`); A5 uses `files/new_file@1` and
   `files/move_file@1` (spec change 30).
2. **R3 in M1 with stand-ins:** `sql` recording sink (provider-sql), fixed
   `llm` text and logging `notify` in the worker; shipped `schedule/cron@1`
   instead of `schedule/due@1` (spec change 29, ADR 0041).
3. **Live-test findings fixed:** validate and plan check trigger fields
   against the manifest and report `FLOW-TRIGGER-FIELD-UNKNOWN` with line and
   column (manifest field `events[].envelope`, spec change 31); an expression
   error names its step.
4. **Replay checkpoint:** M2 (open below).

## Findings of the live test

- Fixed: a trigger field the trigger does not supply (`${trigger.time}` on
  `files/new_file`) is now an error at validate and plan.
- Fixed: an expression error reports the step (`"step": "summary"`).
- Found and fixed while running R3: `env.*` was empty at run time; the
  interpreter now receives the values of the environment. The values are not
  pinned in the lock (spec change 32, open for M2).
- Found in the first hour of the continuous operation (fixed after the commit
  under test, so the reference VM keeps the old form): documents in jsonb
  columns (event envelope, manifest, config, audit detail, action call and
  answer, deployment lock, idempotent bodies, command answers) were stored
  as JSON strings, because callers encoded them before the pool codec
  encoded them again. Flow decoded twice and worked; SQL on the fields did
  not. Callers now pass the value, migrations 0003 unwrap old rows, and every
  DB test fails if a document column holds a string. The evidence script
  reads both forms.

## Open

- Replay checkpoint per run (M2), with a benchmark gate; together with
  pinning environment values in the lock (spec change 32).
- No command to retire a deployment in M1: the R3 demo workflow of the dev
  stack fires every minute until the stack is reset.
- FA-15 test section of the format (fixtures, virtual clock, regression
  files): M3 in 1.11 ("Testläufe"); M1 has the dry run `flow workflow test`.
- `flow-api` as its own process with the RBAC of M2; CLI sign-in outside the
  dev realm (device grant).
- From WP8: P-41/T-69, the sequence counter of T-39, the back channel at
  `flow-edge`, CA rotation under load, the OpenSSL notice for the SBOM.
- LibreChat acceptance (R5) later (client decision).
