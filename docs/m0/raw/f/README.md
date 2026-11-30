# Raw data, spike (f)

Produced on 2026-11-16 on the reference host (see `../../README.md`).

```sh
cd spikes/f-contract
uv sync --locked
docker compose -p flow-spike-f up -d --wait
for n in 1 2 3; do uv run --locked python -m flowspike.harness --run "$n" > "../../docs/m0/raw/f/run-$n.log" 2>&1; done
uv run --locked python -m flowspike.summarize
docker compose -p flow-spike-f down -v
```

- `run-<n>/<scenario>.json`: full result of one scenario (A ingress kill and
  latency, B stream restart, C event ids, D poll, E takeover, F backpressure,
  G rate, H heartbeat, I actions and back channel, J conformance, L artifacts).
- `run-<n>.log`: one status line per scenario.
- `summary.json`: the measures of MP-f per run.
