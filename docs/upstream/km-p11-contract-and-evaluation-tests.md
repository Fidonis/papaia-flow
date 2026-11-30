# KM-P11: Contract and evaluation tests for service callers and the delegating entry

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-13 |
| Dependencies | KM-P04 to KM-P10, KM-P12. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- Tests at `f62ec8c` cover persons only (`src/tests/test_rbac.py`,
  `src/tests/test_service.py`). There is no service caller and no
  delegating entry.
- The gold set (`eval/goldenset.example.yaml`) knows `single`, `multi` and
  `abstention` for sources. It cannot express "this task belongs to the
  delegating entry", because `eval/run_eval.py` routes sources only.

## Proposal

- Test suite: cases for service callers (KM-P04 to KM-P09) and for the
  delegating entry (KM-P10, KM-P12), as listed in those proposals.
- Gold set: a new kind for assistant entries (`expect: [<entry id>]`) scored through
  `find_agent`. The example gold set gets workflow tasks that expect the
  delegating entry.

## Acceptance criteria (tests)

- The suite contains the cases above and passes.
- The evaluation set contains workflow tasks; Hit@1 and Hit@3 for source
  questions do not drop against the run before the change.

## Security impact

Regression guard for KM-P04 to KM-P10 and KM-P12.
