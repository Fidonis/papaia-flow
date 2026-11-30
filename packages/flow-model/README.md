# papaia-flow-model

The run state machine of part 1.3 as an executable model (AR-26), without I/O.
It defines which run transitions exist, how a step attempt proceeds (claim,
attempt mark, call, report) and what the engine does on crash, lease expiry,
signal, cancel, kill switch and outage of `flow-control`.

The property test generates seeded event sequences and checks the invariants
after every event. The execution layer (WP4) is bound to this model by a
conformance test.

- `FLOW_MODEL_SEQUENCES` — number of sequences (default 10,000; nightly 1,000,000)
- `FLOW_MODEL_SEED` — start seed (default: random; always printed)

Counterexamples are added to `tests/regressions.json` and replayed in every run.
