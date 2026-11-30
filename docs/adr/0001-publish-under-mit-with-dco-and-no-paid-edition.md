---
adr: 0001
title: Publish under MIT with DCO and no paid edition
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - license
  - governance
supersedes: null
superseded_by: 0109
---

# 0001. Publish under MIT with DCO and no paid edition

> Superseded in part by ADR 0109 on 2026-11-19: the clause "there is no paid
> edition" no longer held for the separable tree `editions/standalone/`.
>
> Restored by ADR 0181 on 2026-11-24: the clause "there is no paid edition"
> applies to the whole repository again, `editions/` included. The standalone
> edition is MIT licensed like every other artefact, there is no paid or
> differently licensed edition, and this record holds in full.

## Context

The product, the provider contract (specification and schemas), the SDK, the conformance test suite, the provider template and the examples need one license before the first commit. The client decided on MIT (decision A1, 15.11.2026), replacing the Apache-2.0 proposal of part 4. The sister modules of papAIa use MIT with the notice "Copyright (c) 2026 Fidonis GmbH and contributors".

## Decision

- All artefacts of this repository are licensed under MIT; the copyright notice follows the sister repositories.
- Contributions are accepted inbound = outbound under MIT. No CLA. Every commit carries `Signed-off-by` (DCO 1.1, OS-18), enforced by C4-01.
- There is no paid edition and no code that gates features by license (C4-04). Enterprise guarantees are delivered by the open product plus service contracts (part 4.8).
- No `NOTICE` file is maintained; the patent-clause statements of part 4 for Apache-2.0 do not apply.

## Consequences

- **Positive**: same license as the other papAIa modules; simplest terms for providers built by customers.
- **Negative**: no explicit patent grant from contributors (Apache-2.0 would have one).
- **Neutral**: the dependency policy (ADR 0019) is unchanged.

## References

- Specification: ENTSCHEIDUNGEN A1, A2; OS-40 to OS-45; E11
