---
adr: 0063
title: Runs by deployment digest, values pinned in the lock file, replay checkpoint
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - runtime
  - release
supersedes: null
superseded_by: null
---

# ADR 0063: Runs by deployment digest, pinned values, replay checkpoint

## Context

AR-05 says a run references exactly one deployment digest. In M1, the field
`deployment_digest` of a run held the *definition* digest: two deployments
of the same text with other lock files were the same workflow for the
interpreter. `env.*` was read from the process at every replay, so a value
changed between two decisions of one run changed its replay (ADR 0041; spec
change 32, accepted by the client for M2). ADR 0030 measured the cost of the
replay: 8.2 ms per decision at 10,000 items.

## Decision

1. **Pinned values (spec change 32).** The lock file gets the component
   `values`: every variable the definition reads that is not `governed`,
   with value and using steps. Governed values stay in `governed`.
   * A change of a pinned value changes the deployment digest, shows in the
     capability diff and in drift (`pinned value changed`).
   * For the change class it does not count. The same definition with
     another pinned value is `cosmetic` and taken over by the adopt path
     (SE-56 a, one person); before, such a value took effect with no person
     at all.
   * A governed value still needs a release.
2. **Runs by deployment digest (AR-05).**
   * The interpreter keeps workflows by deployment digest, each with the
     values of its lock file. A run, its triggers and its retries name the
     deployment digest.
   * A run starts only from an active deployment.
   * A run of a superseded deployment is loaded on demand by its digest
     (also after a restart), so it finishes with its own definition and
     values.
3. **Older runs.** A run started before this change names the definition
   digest. It is found by that digest and reads the values of the process,
   as in M1. A lock file without `values` behaves the same.

4. **Replay checkpoint (ADR 0030).** Per run, flow-control keeps the values
   of control steps it has computed: `for` items, `switch` and `repeat`
   conditions, `set` and `transform`, and the position after the last
   `for` iteration walked to its end, with the step outputs it left.
   * A replay sees the same trigger, start time, pinned values and records,
     so these values cannot differ. A test drives a run through `for`,
     `switch`, `try` and `repeat` with and without the checkpoint and
     compares every decision.
   * The checkpoints live in memory, for the 1,024 most recent runs. After
     a restart or for an older run, the next decision replays in full and
     builds the checkpoint again. A failed expression is never kept.
   * Compensation (`scope_at`) replays in full.

Measured with `docs/m2/bench/replay.py` (one `for@1` over 10,000 items, one
effect step per item, no database; arm64 laptop, 2026-11-16; raw data in
`docs/m2/raw/replay-*-for-10000.json`):

| | Total planning | Decision at 0 / 5,000 / 9,500 recorded steps |
|---|---|---|
| Full replay | 83.95 s | 6.85 / 8.29 / 11.07 ms |
| With checkpoint | 24.31 s | 6.87 / 2.47 / 2.39 ms |

With the checkpoint the time per decision no longer grows with the
history. What remains is the planning of the next step: each expression
sends its scope, including the trigger with its 10,000 items, to the
expression helper.

## Consequences

* After the upgrade, a rollback to a release approved before it plans
  another deployment digest (the lock file has the new component) and is
  refused with `FLOW-ROLLBACK-POLICY-CHANGED`: submit it again.
* Changing a value in the environment file no longer reaches running
  workflows by itself. Drift lists the pinned value, and the adopt path takes
  it over.
