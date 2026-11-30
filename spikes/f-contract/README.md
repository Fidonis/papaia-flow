# Spike (f): provider contract v1alpha

Throwaway code for M0 spike (f). Record: `docs/m0/MP-f.md`. Raw data:
`docs/m0/raw/f/`.

## What is here

| Path | Role |
|---|---|
| `openapi/flow-side.v1alpha.yaml` | Endpoints Flow offers to providers (written first) |
| `openapi/provider-side.v1alpha.yaml` | Endpoints a provider offers to Flow (written first) |
| `flowspike/ingress.py` | flow-ingress stand-in: sessions, long-poll subscriptions (= heartbeat), events, artifacts |
| `flowspike/control.py` | flow-control stand-in: lease assignment, disturbed flag, poll planning, action jobs, back channel to flow-edge, run consumer |
| `flowspike/edge.py` | flow-edge stand-in for the back channel, no database |
| `flowspike/worker.py` | worker stand-in (fetch pool and actions), no database |
| `flowspike/mqtt_provider.py` | provider `mqtt`, stream, stateless |
| `flowspike/sql_provider.py` | provider `sql`, actions `query`/`execute`, trigger `new_rows` (pull) |
| `flowspike/edge_device.py` | remote provider using only outgoing connections (back channel) |
| `flowspike/bad_provider.py` | reference provider with 10 switchable contract violations |
| `flowspike/conformance.py` | mini flow-provider-test, levels `core` and `pull` |
| `flowspike/harness.py` | scenarios A to L, one run per call |

The Flow-side processes and the providers run on the host so the harness can
SIGKILL them. PostgreSQL 18 and Mosquitto run in Docker (compose project
`flow-spike-f`, ports 56501 and 56502 on 127.0.0.1). The spike processes use
ports 56510 to 56514.

## Reproduce

```sh
cd spikes/f-contract
uv sync --locked
uv run --locked python validate_openapi.py
docker compose -p flow-spike-f up -d --wait
for n in 1 2 3; do uv run --locked python -m flowspike.harness --run "$n"; done
uv run --locked python -m flowspike.conformance --url http://127.0.0.1:56513  # needs sql_provider running
docker compose -p flow-spike-f down -v
```

One run takes about 7 minutes. Each run uses fresh tables and new
subscription ids. Process logs go to `out/logs/` (not committed).

## Spike-only shortcuts

- No mTLS and no signed deliveries: the instance is named in the header
  `flow-provider-instance`.
- Fault injection: table `faults` (ingress), environment variables
  `SPIKE_F_*` (worker, mqtt provider, device) and the input field
  `_spike_fault` (sql provider).
- Deduplication by `(source, id)` is permanent, not limited to the 24 h window.
- The tables are a minimal stand-in for the event table of spike (a), which ran
  in parallel.
