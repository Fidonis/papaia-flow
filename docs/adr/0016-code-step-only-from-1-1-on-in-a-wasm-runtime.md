---
adr: 0016
title: Code step only from 1.1 on, in a WASM runtime
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - execution
  - security
supersedes: null
superseded_by: null
---

# 0016. Code step only from 1.1 on, in a WASM runtime

## Context

A user code step needs a strong sandbox; its effort does not fit 1.0.

## Decision

- No code step in 1.0. From 1.1 on, code steps run in a WASM runtime (wasmtime) in `flow-runner`.

## Consequences

- **Positive**: smaller 1.0 attack surface.
- **Negative**: some use cases wait for 1.1.

## References

- Specification: E7 (part 0 numbering differs); 3.5; P-24
