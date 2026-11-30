# MP-h — Backups: UNLOGGED table and freeze

Spike (h) of M0 (specification part 5.3 (h); OP-18, OP-21, OP-92, OP-93,
B-06, B-08, SE-39 b, P-01, P-05, GW-20). Code: [`spikes/h-backup/`](../../spikes/h-backup/README.md).
Runs: 15 to 16 November 2026 on the reference host of [README](README.md)
(Docker Desktop, not the G0-4 Linux VM). Raw data: [`raw/h/`](raw/h/).

## Verdict

**Go with fallback** (recommendation; the decision belongs to the client).
The abort criterion "a backup path keeps tokens" is formally met by the cold
copy (path D). All other rows are met. The fallback below closes path D and was
measured; without it the verdict is **Stop** for OP-18 as written.

## Thresholds and results

| Measure | Threshold (frozen) | Measured | Met | Raw data |
|---|---|---|---|---|
| Token rows after restore: A papaia-ctl backup equivalent | 0 | 0 (3 of 3 runs) | yes | `restore-*.jsonl` |
| Token rows after restore: B `pg_basebackup` | 0 | 0 (3/3) | yes | `restore-*.jsonl` |
| Token rows after restore: C point-in-time recovery | 0 | 0 (3/3); logged rows up to the target present, rows after the target absent | yes | `restore-*.jsonl` |
| Token rows after restore: D cold copy after clean shutdown | 0 | **2000 of 2000 (3/3)** | **no** | `restore-*.jsonl` |
| Token rows after database crash (`docker kill -s KILL`) | 0 (OP-18, SE-39 b) | 0 (6/6) | yes | `restore-*.jsonl` |
| Fallback: usable tokens bound to the writing server start, paths A–D, clean restart, crash | 0 | 0 on every path (3/3) | yes | `restore-20261116T0028*.jsonl` |
| Pause 30 s / 2 min / 10 min: duplicate effects | 0 | 0 in all 11 runs | yes | `pause-*.json` |
| Pause: lost events | 0 | 0 in all 11 runs (every acknowledged event stored, every stored event has a run) | yes | `pause-*.json` |
| Pause: `needs_review` per duration | counted; ≤ `at_most_once` steps in flight (B-06) | 30 s: 0/3, 0/3; 60 s: 2/2; 2 min: 3/3; 4 min: 2/2; 6 min: 3/3; 10 min: 2/2, 1/1 (needs_review / in flight) | yes (never above in-flight count) | `pause-*.json` |
| `flow_freeze_seconds` deviation | ≤ 5 s | ≤ 0.84 s (11 runs) | yes | `freeze_log`, `metric` in `pause-*.json` |
| Highest pause without `needs_review` and `needs_reauth` | measured; becomes target value | **30 s** with actions in flight (60 s already produces `needs_review`); 600 s with no step in flight | measured | `pause-30s-*`, `pause-60s-*`, `pause-600s-action0-*` |

Database crash during `caller` sections (3-step sections, SIGKILL on flow-db,
5 s down, 3 runs): every section that was alive at the crash and needed a
further exchanged token ended in `needs_reauth` (2, 1, 8); no duplicate effect,
no lost event, all runs terminal (`crash-*.json`, files from 01:03 on).

### Pause runs

Frozen together with `docker compose pause`: flow-db, control, both workers.
Not frozen: trigger provider (resends until acknowledged) and the SQL target.
Action = transaction at the target held open for `action` seconds; action
deadline 60 s; subject token lifetime 300 s; exchanged token ≤ 300 s.

| Run | Pause s | Action s | Rate /s | Real pause s (lower–upper) | `flow_freeze_seconds` | Deviation s | Runs | Lost events | Duplicate effects | `at_most_once` in flight | `needs_review` | `caller` in flight | `needs_reauth` | Drained |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `pause-30s-action0-20261116T000234` | 30 | 0 | 3 | 30.00–30.20 | 29.38 | 0.82 | 359 | 0 | 0 | 0 | 0 | 0 | 0 | yes |
| `pause-30s-action2-20261115T235748` | 30 | 2 | 3 | 30.00–30.21 | 29.38 | 0.83 | 360 | 0 | 0 | 3 | 0 | 0 | 0 | yes |
| `pause-30s-action2-20261116T000016` | 30 | 2 | 3 | 30.00–30.16 | 29.95 | 0.21 | 361 | 0 | 0 | 3 | 0 | 1 | 0 | yes |
| `pause-60s-action2-20261116T012340` | 60 | 2 | 3 | 60.00–60.21 | 59.42 | 0.79 | 448 | 0 | 0 | 2 | 2 | 3 | 0 | yes |
| `pause-120s-action0-20261116T000937` | 120 | 0 | 3 | 120.01–120.21 | 119.37 | 0.84 | 627 | 0 | 0 | 0 | 0 | 0 | 0 | yes |
| `pause-120s-action2-20261116T000442` | 120 | 2 | 3 | 120.00–120.17 | 119.37 | 0.79 | 627 | 0 | 0 | 3 | 3 | 0 | 0 | yes |
| `pause-240s-action2-20261116T004033` | 240 | 2 | 3 | 240.00–240.25 | 239.46 | 0.79 | 982 | 0 | 0 | 2 | 2 | 3 | 0 | yes |
| `pause-360s-action2-20261116T004856` | 360 | 2 | 3 | 360.00–360.17 | 359.35 | 0.82 | 1337 | 0 | 0 | 3 | 3 | 1 | 0 | no (49 open) |
| `pause-600s-action0-20261116T002854` | 600 | 0 | 3 | 600.01–600.17 | 599.38 | 0.80 | 2049 | 0 | 0 | 0 | 0 | 0 | 0 | yes |
| `pause-600s-action2-20261116T001315` | 600 | 2 | 3 | 600.00–600.16 | 599.33 | 0.83 | 2050 | 0 | 0 | 2 | 2 | 1 | 1 | no (762 open) |
| `pause-600s-action2-20261116T010906` | 600 | 2 | 1 | 600.00–600.17 | 599.57 | 0.60 | 688 | 0 | 0 | 1 | 1 | 3 | 3 | yes |

"Not drained": after 6 and 10 minutes at 3 events/s the resent backlog
exceeded the 2 × 4 worker slots within the 240 s drain window; the open runs
were queued, not lost, but their completion is not shown by these runs. The
10-minute case was repeated at 1 event/s with a 900 s drain window and drained
completely. Runs before 01:03 used one-step `caller` sections, later runs
three-step sections (`CALLER_STEPS=3`).

## Findings

1. **Cold copy keeps the UNLOGGED table.** After a clean shutdown PostgreSQL
   18.3 does not reset unlogged relations; a file copy then carries every
   token into the restored server, and so does a clean restart of the same
   server (row `X0`). Hot paths (pause + tar as papaia Core does it, base
   backup, PITR) and a crash reset the table as expected.
2. **Fallback measured:** store `pg_postmaster_start_time()` of the writing
   server with each token and treat a token as usable only while it equals the
   current server's start time. Every restore path, a clean restart and a crash
   then leave 0 usable tokens. Cost: a clean database restart also sends live
   `caller` sections to `needs_reauth` (same effect as a crash today). The
   recovery hold (OP-21) additionally truncates the table, as part 5.3 (h)
   proposes; that step alone would depend on the operator using the hold.
3. **Lease extension works.** The 1 s ticker detected every freeze on the
   monotonic clock and extended all running leases before expiring any; no
   lease expired because of a pause and no worker result was refused.
4. **`needs_review` after a pause comes from the action deadline, not from
   Flow.** An `at_most_once` action in flight is cancelled on resume once its
   own deadline (60 s here) has passed; the outcome is unclear, so the run
   goes to `needs_review`, never above the number in flight (B-06 holds at
   2 and 10 minutes). The highest pause without `needs_review` is therefore
   bounded by the shortest action deadline minus elapsed action time; with
   actions in flight 30 s held and 60 s did not.
5. **`needs_reauth` after a pause** occurred only for `caller` sections whose
   300 s subject token expired during the 10-minute pause, as B-06 allows. With
   P-01 (300 s) and P-05 (≤ 10 min) no pause longer than the remaining subject
   lifetime can be free of `needs_reauth` while a `caller` section is alive.

## Proposed target value (OP-93)

Freeze target for the volume backup: **≤ 30 s** (highest measured pause
without `needs_review` and `needs_reauth` under load with actions in flight).
B-06 as worded (2 min and 10 min with bounded `needs_review`/`needs_reauth`)
is met. The actual duration of `papaia-ctl backup` for a Flow volume was not
measured (needs a realistic data volume) and decides whether 30 s is
achievable; if not, B-06 should be worded on the measured backup duration
(F12).

## Deviations from the spike brief

- Own minimal prototype instead of the prototype of spike (a) and the token
  table of spike (b) (all ran in parallel). Token exchange simulated, no
  Keycloak.
- Path A reproduces what `tools/lib/sh/backup.sh` of papaia Core does for a
  volume (pause the containers using the volume, tar with `alpine:3`, unpause;
  restore by untar). It is equivalent, not identical: `papaia-ctl` itself was
  not run. Note: `papaia-ctl backup` pauses only the containers that mount the
  volume (flow-db), not control and workers; that variant was not measured.
- Pauses ran on Docker Desktop (linuxkit VM, cgroup freezer), not on the G0-4
  Linux host. Three pause durations were added (60 s, 4 min, 6 min) to bound
  the target value.
- Freeze detection threshold 3 s (`FREEZE_DETECT`), ticker 1 s.

## Reproduce

```bash
cd spikes/h-backup
uv sync --locked
./restore.sh          # restore paths and crash, ~20 s, writes raw/h/restore-*.jsonl
docker compose build
./run_all.sh          # all pause and crash runs, ~80 min, writes raw/h/*.json
```
