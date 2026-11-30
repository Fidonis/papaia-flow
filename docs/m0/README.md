# M0 measurement records

One record per spike (MP-a, MP-b, MP-c, MP-d, MP-f, MP-g, MP-h). Every record
names the thresholds (frozen as written in the specification, part 5.3), the
setup, the command that repeats the run, the measured values with the path of
the raw data under `docs/m0/raw/<spike>/`, and the verdict: Go, Go with
fallback, or Stop. A threshold counts as met only if the record shows a
reproducible run that meets it.

| Spike | Record | Recommended verdict (pending decision by the client) |
|---|---|---|
| (a) Queue and engine on PostgreSQL | [MP-a](MP-a.md) | Go with condition: three nightly runs on the reference VM outstanding; wake-up max 8.97 s > 5 s (p95 4.46 s); open transaction grows the queue table |
| (b) Token custody and Keycloak Standard Token Exchange V2 | [MP-b](MP-b.md) | Abort criterion formally met with a synthetic lifetime distribution (needs_reauth 14.8 % > 2 %); decision needs real LibreChat data; all other thresholds met; RR2: yes |
| (c) CEL implementation | [MP-c](MP-c.md) | Go with `cel-expr-python` 0.1.4 (own test set, not the official conformance suite; editor call not demonstrated) |
| (d) Editor round trip and usability | [MP-d](MP-d.md) | Go (first four rows met with text-patch writing; test persons not done) |
| (f) Provider contract | [MP-f](MP-f.md) | Go with conditions for the draft; not ready to freeze (OP-07 conflict, heartbeat and lease rules missing in 1.7, third-party build probe not done) |
| (g) Egress enforcement on Compose | [MP-g](MP-g.md) | Go with condition (`internal` plus isolated gateway mode required); daemon and host restart and Linux reference host outstanding |
| (h) Backups: UNLOGGED table and freeze | [MP-h](MP-h.md) | Go with fallback (cold copy keeps tokens; binding to server start time plus recovery hold measured); freeze target proposal 30 s |

Reference host for all runs unless a record says otherwise: macOS 26.3 on
Apple silicon (16 CPU, 128 GB), Docker Desktop 29.2.1 with a linuxkit VM
(kernel 6.12.68, 16 vCPU, 31 GB). This is not the reference VM of G0-4
(11 vCPU / 17 GB Linux host); records state where that matters.

## Closure

M0 closed on 2026-11-16 by the client: verdicts as recommended, ADRs 0002 to 0006, 0008, 0009, 0011, 0012, 0021 and 0022 accepted (see each ADR's decision record), change list in [spec-changes.md](spec-changes.md), spike code archived under tag `m0`.
