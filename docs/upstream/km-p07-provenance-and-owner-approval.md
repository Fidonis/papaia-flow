# KM-P07: Provenance in answers to service callers; roles only with owner approval

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-14; SE-86 (process reference), SE-87 (input for Flow's recipient check) |
| Dependencies | KM-P04. Owner-approval check: papaia-manager. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- Answers carry no statement of who asked (`src/service.py:262-288`,
  `src/service.py:300-321`, `src/service.py:441-458`). Flow cannot show the
  run identity behind a lookup or check recipients against it.
- Entries have an `owner` field (`src/mapstore/models.py:175`, read in
  `src/mapstore/loader.py:175`), but nothing ties a role grant for a service
  principal to that owner's approval.

## Proposal

- Answers to `service` callers carry
  `provenance: {caller_type: "service", principal: <azp>}` on every surface
  (MCP, REST). Person answers stay unchanged.
- README: only the owner of a source grants a service principal a role
  that opens that source.
- The management service compares role grants of service principals with
  recorded owner approvals and reports a grant without one.

## Acceptance criteria (tests)

- The answer to a service token contains the provenance field with its
  `azp`; the answer to a person token does not.
- Management-service test: a role grant without the documented approval of
  the source's `owner` is reported.

## Security impact

Gives Flow what it needs for its recipient check (SE-87). Keeps the decision
about a source's reach with the source's owner.
