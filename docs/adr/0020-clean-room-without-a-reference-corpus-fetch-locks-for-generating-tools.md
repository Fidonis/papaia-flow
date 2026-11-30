---
adr: 0020
title: Clean room without a reference corpus; fetch locks for generating tools
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - clean-room
supersedes: null
superseded_by: null
---

# 0020. Clean room without a reference corpus; fetch locks for generating tools

## Context

Copying from another workflow tool must be excluded without keeping its code as a reference (4.3).

## Decision

- Nobody with write access opens the source of the protected tool; the rules are in `docs/clean-room.md`.
- No reference corpus in CI; instead prevention (OS-15), own scans without foreign corpus (C4-04, C4-05: `scripts/check_foreign_marks.py`) and an external similarity audit before release (OS-88).
- Tools that generate code are technically locked from fetching that material (C4-15).

## Consequences

- **Positive**: no contamination through hit reports.
- **Negative**: residual risk until the external audit.

## References

- Specification: 4.3; OS-10 to OS-16, OS-88; C4-04, C4-05, C4-15
