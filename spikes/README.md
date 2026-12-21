# M0 spikes

Throw-away experiments (part 5 of the specification). Rules:

- One directory per spike: `a-queue`, `b-token`, `c-cel`, `d-editor`,
  `f-contract`, `g-egress`, `h-backup`, `i-wasm`. Each is its own uv (or npm) project so
  that its dependencies never enter the product lockfile; `make check-licenses`
  still checks them against the allowlist.
- Each spike has a `README.md` with the command that reproduces every
  measurement; results go to `docs/m0/MP-<x>.md`, raw data to `docs/m0/raw/<x>/`.
- Spike code is not product code. M1 starts with empty `services/`, `packages/`
  and `apps/`; taking code over requires a review as for new code.
- Thresholds are frozen as written in the specification. Deviations are
  recorded as findings, never by reinterpreting a threshold.
