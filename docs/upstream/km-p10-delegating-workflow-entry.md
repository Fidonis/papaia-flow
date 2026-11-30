# KM-P10: Delegating workflow entry and the `find_workflows` contract

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-11 (reframed per C2); review panel roadmap item 13; FA-26 (Flow side) |
| Dependencies | None in the map. Flow side: `find_workflows` v2 (description search plus the fields below). |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

Under C2 the map holds no entry per workflow. It holds one static entry
that delegates to Flow's live `find_workflows`, as Studio does for its apps.
At `f62ec8c` an assistant entry is returned by `find_agent`
(`src/service.py:290-321`) with `delegate_when`, `uses` and `access`
including `key_tools`. Nothing tells the caller that the entry is a
pointer to a live lookup rather than a single assistant, and the fields a caller
needs to start a workflow are not defined anywhere.

## Proposal

- Map: an assistant entry may declare `delegates: live_lookup`. `find_agent`
  and `list_topics` then return `"delegating": true` and an instruction to
  call the named `key_tools` (here `find_workflows`) with the person's own
  token. Trimming by `required_roles` is unchanged.
- Flow (documented here as the contract the entry points to):
  `find_workflows` returns per workflow `name`, `title`, `description`,
  `invocation` (`run_workflow`), `asynchronous`, `approval_step`,
  `input_schema`. Results are trimmed by Flow's own folder bindings. The
  contract is shared with Studio's `find_apps`.
- The map never stores workflow names (no leak, no map identity in Flow).

## Acceptance criteria (tests)

- A `delegates: live_lookup` entry comes back from `find_agent` with
  `delegating: true`, its `key_tools` and the instruction; a caller without
  its role does not see it.
- An entry without the field is unchanged.
- Flow contract test: `find_workflows` returns the seven fields; two users
  with different folder bindings get different lists.

## Security impact

Workflow names and descriptions stay in Flow and are trimmed there per
person. The map adds one static, role-trimmed pointer.
