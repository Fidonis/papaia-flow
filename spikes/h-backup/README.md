# Spike (h): UNLOGGED session-token table and freeze

Throw-away experiment for M0 spike (h) (specification part 5.3 (h); OP-18,
OP-92, OP-93, B-06, B-08). Results: [`docs/m0/MP-h.md`](../../docs/m0/MP-h.md).

## Contents

| File | Purpose |
|---|---|
| `restore.sh` | Part 1: fill an UNLOGGED token table, restore via four paths and after a crash, count rows |
| `spike_h/control.py` | `flow-control` stand-in: database owner, ingress, worker protocol (lease 30 s, heartbeat 10 s, fencing), UNLOGGED token table, freeze detection and lease extension, metric `flow_freeze_seconds` |
| `spike_h/worker.py` | worker stand-in without database access; acts on the SQL target |
| `spike_h/feeder.py` | trigger provider stand-in; resends until acknowledged |
| `target-init/` | schema of the non-idempotent SQL target |
| `run_freeze.py` | part 2: one freeze (`docker compose pause`) or crash run with analysis |
| `run_all.sh` | the full series used for MP-h |

This is a minimal prototype of its own, not the queue prototype of spike (a)
and not the token custody of spike (b) (all three ran in parallel). Token
exchange is simulated: control issues an "exchanged token" valid for
`min(300 s, remaining subject lifetime)` (P-01, P-05) instead of calling
Keycloak.

## Reproduce

```bash
cd spikes/h-backup
uv sync --locked
./restore.sh                      # part 1, about 20 s
docker compose build
./run_all.sh                      # part 2, about 55 min
uv run --locked python run_freeze.py pause --seconds 120 --action-seconds 2   # one run
docker compose -p flow-spike-h down -v
```

Ports (loopback only): 56701 flow-db, 56702 SQL target, 56780 control.

## Dependencies

| Package | License (checked in the installed metadata) |
|---|---|
| asyncpg | Apache-2.0 |
| aiohttp and its dependencies (aiohappyeyeballs, aiosignal, attrs, frozenlist, idna, multidict, propcache, yarl) | Apache-2.0 / MIT / PSF-2.0 / BSD-3-Clause |

Checked with `uv run --locked python ../../scripts/check_licenses.py --project .
--allowlist ../../license-allowlist.toml --ignore spike-h-backup`.
