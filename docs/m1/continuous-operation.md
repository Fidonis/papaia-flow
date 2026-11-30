# Continuous operation of R3 and A5 (M1 exit)

Runbook for the exit criterion of M1 (1.11): R3 and A5 run for 14 days
without a lost run and without a duplicate effect, with a restart of the
Docker daemon and of the host in the middle. It runs on the reference VM of
G0-4, which this repository does not provision. Everything below is done by
the operator on that VM; the counts come only from the script, never from
estimates.

## 1. Reference VM

| Item | Value (G0-4, capacity model 2.9) | Record in |
|---|---|---|
| VM | 11 vCPU, 17 GB RAM; a second VM as counterpart is not needed for R3 and A5 | `evidence/versions.txt` (`cpus`, `memory_bytes`) |
| Host OS | Linux, named distribution and kernel | `versions.txt` (`PRETTY_NAME`, `kernel`) |
| Docker | Engine and Compose version named | `versions.txt` (`docker`, `compose`) |
| Disk | SSD, at least 40 GB free for images, database and evidence | operator note in `evidence/notes.md` |
| Clock | NTP synchronised, time zone of the host irrelevant (the stack uses UTC; R3 uses Europe/Berlin) | `notes.md` |
| Images | built from the commit under test | `versions.txt` (`commit`, image ids) |

The VM runs nothing else during the 14 days. Monitoring of the VM itself
(CPU, memory, disk) is recorded by the operator's usual tooling and attached
to `notes.md` at the end; it is not a pass criterion.

## 2. Setup

```sh
git clone <repository> papaia-flow && cd papaia-flow
git checkout <commit under test>
make bootstrap
make dev-flow-up       # writes deploy/compose/dev/.env once
make dev-demo-a5       # must end "succeeded"
```

Do not run `make dev-demo-r3` on the VM: M1 has no command to retire a
deployment, and the demo workflow would fire every minute for the whole
14 days. (From M2 on, `flow workflow retire <name> --reason …` ends it;
ADR 0054.) The first `collect` after one hour shows whether R3 runs.

Then activate the two definitions of the continuous operation (same sign-in
as the demos, `deploy/compose/dev/demo/lib.sh`):

```sh
uv run --locked flow workflow apply deploy/reference/r3-continuous.yaml
uv run --locked flow workflow apply deploy/reference/a5-continuous.yaml
```

| Workflow | Trigger | Load over 14 days |
|---|---|---|
| `r3-continuous` | `schedule/cron@1`, every minute, `catch_up: all` (each due time must fire, also after a restart) | 20,160 due times |
| `a5-continuous` | `files/new_file@1` in `a5-feed/`; the feeder drops one PDF every 60 s | about 20,160 files |

R3 uses the stand-ins of ADR 0041 (`sql` recording sink, fixed `llm` text,
logging `notify`). The script counts only `r3-continuous` and
`a5-continuous`; runs of the demo workflows do not mix with the counts.

## 3. Start and run

```sh
deploy/reference/continuous.sh start             # start time, versions, host facts
nohup deploy/reference/continuous.sh feed > evidence/feed.log 2>&1 &
```

Collect a snapshot every day (cron, e.g. 06:00) and after every restart:

```sh
deploy/reference/continuous.sh collect
```

Each snapshot is a directory `evidence/<UTC time>/` with `summary.txt`, the
raw lists behind every count, the container start times and restart
counts, and the boot id of the host.

## 4. Restarts in the middle

| Day | Action | Record |
|---|---|---|
| 5 | `sudo systemctl restart docker` (daemon restart; all containers restart with `restart: unless-stopped`) | time in `notes.md`; `collect` before and 30 min after |
| 9 | `sudo reboot` (host restart; Docker starts on boot, the stack comes back) | time in `notes.md`; `collect` before and 30 min after |

The feeder stops with the host restart and must be started again
(`nohup … feed &`); files it did not drop are not in the ledger and not
expected. Due times of R3 during an outage are caught up (`catch_up: all`,
limit 1440) and therefore expected.

## 5. Pass criteria

Judged on the final `collect` at day 14 plus the grace (default 15 min,
`GRACE_MIN`) over the whole window since `start`:

| Criterion | Count in `summary.txt` | Pass |
|---|---|---|
| No lost run of R3: every due minute has an event and one `succeeded` run | `r3_lost_runs` (list: `r3-missing.tsv`) | 0 |
| No lost run of A5: every file of the ledger has a `succeeded` run | `a5_lost_runs` (list: `a5-missing.txt`) | 0 |
| No duplicate effect: no due time accepted twice, no file with two runs | `r3_duplicate_events`, `a5_duplicate_runs` | 0 |
| `needs_review` within bounds (B-05) | `needs_review` | ≤ `REVIEW_MAX` (default 0; the client may set a bound) |
| Daemon and host restart happened in the window | `containers.tsv` start times, `host.txt` boot id differ between snapshots | both seen |

Supporting evidence, not pass criteria on their own: `repeat-attempts.tsv`
(effect steps with more than one attempt; allowed for idempotent and safe
steps, each needs an explanation in `notes.md`), `sql-standin.txt` (calls
per key at the sql stand-in), `a5-share.txt` (files left in `a5-feed/`,
files in `a5-done/`), `runs-by-state.txt`.

`verdict: PASS` in the final summary and both restarts seen mean the exit
criterion is met. Any other result is reported with the lists as they are;
a failed criterion is not repaired in place but analysed and the 14 days
start again.

## 6. Hand-over

Archive `evidence/` (all snapshots, ledger, `notes.md`) and put the final
`summary.txt` with the commit into `docs/m1/raw/continuous-<date>/`; the M1
report then cites it.
