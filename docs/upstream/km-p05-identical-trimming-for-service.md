# KM-P05: Identical trimming for service callers; `acknowledge` acts as `hidden`

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-04; SE-81; T-18 |
| Dependencies | KM-P04. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- `src/rbac.py:20-37` trims by roles only, which is right, but for
  `on_denied: acknowledge` it returns denied entries as stubs.
- `src/service.py:285-287` adds `denied_sources` to route answers and
  `src/service.py:453-454` returns a stub from `describe`. For a workflow
  caller a stub names a source and its role that no person in the loop asked
  about; the result may be passed on to people without that role.
- `src/mapstore/models.py:216-219`: an entry without `required_roles` is
  visible to every caller. This holds for `service` too and is intended.

## Proposal

- No role lifts trimming for any caller type (unchanged rule, now tested
  for both).
- For `caller_type == service`, `split_by_visibility` returns no
  acknowledged entries; `describe` answers `unknown_source` instead of a
  stub.

## Acceptance criteria (tests)

- Parametrised over role sets: a person token and a service token with the
  same roles get the same set of entry ids from `find_knowledge_source`,
  `plan_lookup`, `find_agent`, `list_topics` and `describe_source`.
- A service token with no matching role gets `no_visible_sources`.
- An `acknowledge` source with the role missing: a person gets the stub, a
  service caller gets no mention and `unknown_source` from
  `describe_source`.

## Security impact

Prevents existence leaks of denied sources through workflow results. No
change for persons.
