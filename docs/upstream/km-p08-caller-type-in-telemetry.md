# KM-P08: Caller type in telemetry and refinement

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-02; SE-83; T-18 |
| Dependencies | KM-P04. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- `src/telemetry.py:113-139` (`record`) and `src/telemetry.py:141-159`
  (`record_outcome`) store a role hash, not the caller type.
- `src/refine.py:83-101` groups support by role-profile hash and
  `src/refine.py:134-138` counts distinct profiles. Workflow traffic is
  repetitive and would look like broad support for a suggestion.

## Proposal

- Each record gains `caller_type` (`person` or `service`).
- Refinement evidence reports both groups separately
  (`occurrences`/`profiles` per caller type). Only `person` support counts
  towards `KM_REFINE_MIN_PROFILES`; `service` support is shown, not counted.
- Admin stats split counts by caller type.

## Acceptance criteria (tests)

- One call with a person token and one with a service token produce
  records with different `caller_type`.
- A candidate supported only by service traffic does not become a
  suggestion; its evidence shows the service count.
- Existing records without the field read as `person`.

## Security impact

Prevents a looping workflow from steering the map's refinement. No new
personal data: the field is a type, not an identity.
