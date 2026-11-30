---
adr: 0002
title: Use one CEL-based implementation as expression language
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - format
  - expressions
supersedes: null
superseded_by: null
---

# 0002. Use one CEL-based implementation as expression language

## Context

Expressions in definitions need a small, side-effect-free language with a hard time limit and an inspectable syntax tree (AR-07, AR-08, AR-47, SE-30). Three Python candidates exist; none documents interruptible evaluation. Spike M0 (c) decides.

## Decision

- The expression language is a documented subset of CEL.
- Exactly one implementation is used; it is chosen by spike (c) against the thresholds of MP-c and recorded here when the ADR is accepted.
- Evaluation runs in a helper process without tokens and is aborted from outside (P-42).

## Consequences

- **Positive**: own syntax distinct from other tools (OS-14); standard grammar.
- **Negative**: young implementations; deviations from the specification must be documented.

## References

- Specification: E2; OS-14; AR-07, AR-08, AR-46, AR-47; SE-30; P-42; M0 (c)

## Spike result (M0)

Measured in spike (c), record [MP-c](../m0/MP-c.md), code `spikes/c-cel/`.

- **Chosen implementation**: `cel-expr-python` 0.1.4 (Apache-2.0, wrapper
  around the C++ reference implementation). It is the only candidate that
  passes the own subset test set completely (84/84) and yields the checked
  syntax tree (serialised `CheckedExpr`, read with an own protobuf reader),
  from which the data paths of all R1 and X1 expressions match the expected
  list (31/31). `common-expression-language` exposes no syntax tree and fails
  two cases; `cel-python` fails four cases and has no license metadata.
- **Time limit**: evaluation runs in a helper process without environment
  variables; the parent kills it after 50 ms (P-42) and the abort completed
  within 65 ms in all runs (incl. emulated amd64). Regular expressions use RE2 (linear time); the
  regex bomb (T-33) ends in under 6 ms.
- **Documented deviations**: mixed int/double literals (`1 == 1.0`,
  `1 + 1.0`) are compile errors; comprehensions stop at a fixed iteration
  budget of 10 000 (not configurable from Python); `matches` uses RE2 syntax.
- **Conditions**: the 0.1 series is young and the project takes no outside
  contributions; the wheel statically links abseil, protobuf, the ANTLR4
  runtime and RE2 without shipping their license texts, which the SBOM must
  cover; the protobuf reader depends on the stable `cel.expr` field numbers
  and is pinned by tests.
- **Recommended status**: Accepted after review of MP-c (status stays
  Proposed until then).

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
