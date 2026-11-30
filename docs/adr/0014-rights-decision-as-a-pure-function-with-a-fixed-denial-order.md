---
adr: 0014
title: Rights decision as a pure function with a fixed denial order
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - rbac
  - security
supersedes: null
superseded_by: null
---

# 0014. Rights decision as a pure function with a fixed denial order

## Context

Decisions must be reproducible for simulation (SE-36) and testable without infrastructure.

## Decision

- `evaluate(principal, release, step, call) -> Decision(allow, reason_code, obligations)` is a pure function.
- The first denial wins in the order of SE-16 (`killed`, `undeclared`, `unapproved`, ... `rate_limited`). Every reason code has German and English text that names no invisible object.

## Consequences

- **Positive**: exhaustive unit tests, identical simulation.
- **Negative**: all inputs must be loaded before the call.

## References

- Specification: SE-16; SE-36; T-22, T-61
