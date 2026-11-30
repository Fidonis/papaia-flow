---
adr: 0181
title: Standalone edition is MIT licensed
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - license
  - governance
supersedes: 0109
superseded_by: null
---

# ADR 0181: Standalone edition is MIT licensed

> Supersedes in part ADR 0109: point 6 ("License of the edition:
> undecided") and its partial supersession of ADR 0001, whose clause "there
> is no paid edition" holds again for the whole repository. Integration by
> default, separation by packaging, no runtime license check, every adapter
> in the core, the content of the edition and the boundary check of
> ADR 0109 stay in force.

## Context

ADR 0109 made `editions/standalone/` a separable edition and left its
license open, possibly a license other than MIT. Until a decision the
edition's `LICENSE` read "All rights reserved. The license of this edition
has not been decided yet.", the edition was kept out of every public remote,
it took contributions from Fidonis GmbH only, and `check_foreign_marks.py`
accepted a license notice or SPDX identifier other than MIT under
`editions/standalone/`.

The owner has decided: everything is open source under MIT, explicitly
including the standalone edition.

## Decision

1. **The edition is MIT licensed.** `editions/standalone/LICENSE` is the MIT
   license text identical to the repository's `LICENSE`, with the same
   copyright line. The package metadata of `papaia-flow-standalone` states
   the license expression `MIT`.
2. **The rules of the repository apply to the edition unchanged.** MIT,
   inbound = outbound and the DCO (ADR 0001) hold for `editions/` as for
   every other directory; the edition takes outside contributions on the
   same terms, no contributor license agreement is needed, and it is
   published with the rest of the repository.
3. **There is no paid edition.** The clause of ADR 0001 applies to the
   whole repository, `editions/` included; the partial supersession of
   ADR 0001 by ADR 0109 is withdrawn. No edition is commercial or licensed
   other than MIT.
4. **The check is tightened.** `check_foreign_marks.py` no longer has an
   exception for `editions/standalone/`: a `LICENSE` of Fidonis without the
   MIT grant and an SPDX identifier other than `MIT` fail everywhere,
   including the edition.

## Consequences

- **Positive**: one license for the whole repository; operators of the
  standalone delivery get the same terms as users of the integrated path;
  outside contributions to the edition need no separate agreement.
- **Negative**: a paid edition or one under another license would need a
  new decision superseding ADR 0001 and this record, and could not take back
  what was published under MIT.
- **Neutral**: the separation by packaging stays, so the core still builds
  and tests without `editions/` (`make core-isolated`), and the boundary
  check stays in `make lint`.

## Alternatives considered

- **Keep the license open** — rejected: the owner has decided, and an open
  license keeps the edition out of the public repository.
- **A license other than MIT for the edition** — rejected by the owner.

## References

- ADR 0001 (MIT, DCO), ADR 0109 (integrated by default, standalone as a
  separable edition), ADR 0138 (standalone delivery).
- `editions/standalone/LICENSE`, `scripts/check_foreign_marks.py`.
