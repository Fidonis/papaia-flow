# Spike (b): token custody and Keycloak Standard Token Exchange V2

Throw-away experiment for M0 spike (b) (part 5.3 b of the specification).
Results: [`docs/m0/MP-b.md`](../../docs/m0/MP-b.md), raw data under
[`docs/m0/raw/b/`](../../docs/m0/raw/b/).

## What runs

| Process | Stands in for | Notes |
|---|---|---|
| Keycloak 26.7.0 + PostgreSQL 18.3 (compose project `flow-spike-b`) | IdP | realm built by `spike_b/setup_realm.py`, export without secrets in `realm-export.json` |
| `spike_b.control` (port 56210) | `flow-control` | token custody (AES-256-GCM, per-run key, UNLOGGED table), per-step exchange, leases, `needs_reauth` |
| `spike_b.worker` w1, w2 (pool `exec`) | `flow-worker` | never receives the subject token; logs only metadata and SHA-256 of received tokens |
| `spike_b.target` target-a (56221), target-b (56222) | downstream resource servers | verify signature, issuer, expiry and `aud` = own name |
| `spike_b.harness` | LibreChat + `flow-api` | signs synthetic persons in at client `librechat`, hands the token over with the sampled remaining lifetime |

mTLS between the services is out of scope (as in spike a); a per-pool bearer
secret stands in for the pool identity.

## Reproduce

Requirements: Docker, uv. All ports bind to 127.0.0.1 (56210–56280).

```bash
cd spikes/b-token
uv sync --locked
./run.sh up                                   # stack + realm (writes .env, keys/ on first run)

# Measurement 1: strict section rule (P-05), 5 s margin, 2 x 500 runs, ~7 min
SPIKE_B_SECTION_RULE=strict SPIKE_B_SECTION_MARGIN=5 SPIKE_B_OUT=out/strict ./run.sh procs
SPIKE_B_OUT=out/strict ./run.sh harness --runs 500 --seed 20261115 --dest ../../docs/m0/raw/b/strict
SPIKE_B_OUT=out/strict ./run.sh negative      # T-27, T-04, T-29, T-24/T-74, RR2 (~6 min)
SPIKE_B_OUT=out/strict ./run.sh negative rr2  # RR2 alone; logs person05 out, never run it during a harness

# Measurement 2: lenient rule for comparison (Keycloak behaviour only)
SPIKE_B_SECTION_RULE=lenient SPIKE_B_OUT=out/lenient ./run.sh procs
SPIKE_B_OUT=out/lenient ./run.sh harness --runs 500 --seed 20261115 --dest ../../docs/m0/raw/b/lenient

PYTHONPATH=. uv run --locked python -m spike_b.analyze ../../docs/m0/raw/b/strict
PYTHONPATH=. uv run --locked python -m spike_b.analyze ../../docs/m0/raw/b/lenient
PYTHONPATH=. uv run --locked pytest tests      # validator hint (T-74)
./run.sh down
```

`negative.py` writes to `docs/m0/raw/b/negative.json` (`rr2.json` for the RR2-only
run). `raw/b/lenient-disturbed-by-logout/` is a lenient run that overlapped with
the RR2 logout; it is kept as evidence of logout behaviour only. The first strict run
without margin (`docs/m0/raw/b/strict-margin0/`) was made with
`SPIKE_B_SECTION_MARGIN=0` semantics (the variable did not exist yet).

## Synthetic inputs (not measured in a real installation)

- Remaining lifetime of the person's token at hand-over: uniform on
  [0, 300) s (Keycloak default access token lifespan 300 s); hand-over at a
  random point of the token's life, as for a client that renews only on expiry.
  No LibreChat is part of this environment, so the real distribution and the
  real token path R5 (LibreChat → MCP surface → `flow-api` → `flow-control`)
  were not recorded.
- Step durations uniform on [5, 60] s, seed 20261115.

## Dependencies (runtime of the spike, checked with `scripts/check_licenses.py`)

asyncpg (Apache-2.0), cryptography (Apache-2.0 OR BSD-3-Clause), httpx
(BSD-3-Clause), PyJWT (MIT), starlette (BSD-3-Clause), uvicorn (BSD-3-Clause)
and their transitive dependencies anyio (MIT), certifi (MPL-2.0, ADR 0019
exception), cffi (MIT-0), click (BSD-3-Clause), h11 (MIT), httpcore
(BSD-3-Clause), idna (BSD-3-Clause), pycparser (BSD-3-Clause),
typing_extensions (PSF-2.0). Dev: pytest (MIT) with iniconfig, packaging,
pluggy, Pygments.
