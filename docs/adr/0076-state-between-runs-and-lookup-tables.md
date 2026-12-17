---
adr: 0076
title: State between runs and lookup tables run in flow-control
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - state
  - runtime
  - governance
supersedes: null
superseded_by: null
---

# ADR 0076: State between runs and lookup tables run in flow-control

> Amended by ADR 0186 on 2026-12-16: the proposer of a lookup table approves
> it while `approvals.four_eyes` is off (flagged `selbstfreigabe`); a second
> person approves it while the setting is on.

## Context

FA-34 asks for state between runs and for read-only lookup tables per
folder, within GW-08 (1,000 keys, 64 KiB per value, 16 MiB per workflow).
Acceptance: A3 remembers its reconciliation position over two runs, and of
two runs writing at the same time exactly one succeeds (compare-and-set).

The schema already had `state.get@1` and `state.set@1` with
`scope: workflow | folder`, `key`, `value` and `expected`. Only an
in-memory stand-in executed them.

Workers have no database (B-04). The subflow start (ADR 0064) already
established that flow-control executes steps that need its database at the
claim, without handing them out.

## Decision

1. **Execution.** flow-control executes `state.get` and `state.set` at the
   claim: it writes the attempt mark, executes the step and reports the
   result. No worker sees the step and no token is issued.
2. **`scope: workflow`.** One value per workflow name and key.
   - `state.set` with `expected` writes only while the stored value equals it
     (JSON equality). Otherwise the step ends `conflict` with the current
     value, so the workflow can catch it with `try`.
   - Writers of one workflow are serialised with a transaction lock, so the
     limits and the comparison see one consistent state.
   - The idempotency key of the last write is stored. A repeated attempt with
     that key gets the stored answer without a second effect (AR-13).
   - GW-08 is enforced: a value over 64 KiB, a 1,001st key or a sum over
     16 MiB fails `permanent` with class `state_limit`.
   - The API never reads this state; it is run data.
3. **`scope: folder`: lookup tables.**
   - `state.get` reads the approved version of the table named by `key` in
     the run's folder, or else in the nearest folder above it.
   - `state.set` on a folder fails `permanent` with `read_only`.
   - A table steers runs without a release (for example, which person
     approves a cost centre). So a new version takes effect only after a
     second person approved it: `POST /lookups` proposes (edit right on the
     folder), `POST /lookups/{name}/versions/{n}/decision` decides (approval
     right on the folder). The proposer never decides
     (`FLOW-LOOKUP-SAME-PERSON`). One open proposal per table at a time.
   - Both commands are chained in the governance chain before and after
     their effect (SE-60).

## Consequences

- **Positive:** A3 works without an external store; tables change under four
  eyes and with evidence, without a new release.
- **Negative:** state steps add load to flow-control. They are small and
  bounded by GW-08.
- **Open:** a table editor in the product console (M3 console work).

## References

- FA-34, GW-08, AR-13, B-04, SE-60
- ADR 0064 (subflow start at the claim)
