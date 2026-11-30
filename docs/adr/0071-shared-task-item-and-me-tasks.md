---
adr: 0071
title: Shared task item and GET /me/tasks
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - suite
  - tasks
  - security
supersedes: null
superseded_by: null
---

# ADR 0071: Shared task item and GET /me/tasks

## Context

Decision C6 of the review panel (`docs/m3/review-panel.md`) makes papaia
Studio the home of the shared task inbox. Every module contributes its
items (`docs/m3/studio-integration.md`, question 1). Roadmap item 8 asks for
one item format and an endpoint per person.

Before this ADR, Flow had only the MCP tool `list_tasks`. It returned run
references and no release slots.

## Decision

1. **Format `papaia.task-item/1`.** One JSON object per item:

   | Field | Content |
   |---|---|
   | `format` | `papaia.task-item/1` |
   | `id` | Stable within the source, e.g. `flow:run:42:run_approval`, `flow:release:7:data_owner` |
   | `source` | Module that owns the item and where it is decided (`flow`) |
   | `kind` | `run_approval`, `run_form`, `run_review`, `run_reauth`, `release_slot` |
   | `title` | `{"de": ..., "en": ...}` from fixed sentences plus the workflow name |
   | `subject`, `folder` | Workflow name and folder |
   | `href` | Path in the console of the source, relative to its base URL |
   | `created_at`, `due_at` | ISO 8601 or null |
   | `risk_level` | G/T/H/K for release slots, else null |
   | `ref` | Ids the source needs (`run_id`, or `release_id`, `slot`, `environment`) |
   | `decide` | `{"where": "flow", "max_age_s": 300, "one_click": false}` |

2. **No run data, no decision.**
   - An item carries no run input, no form content and no step output.
   - It carries no action that decides: no approve link and no token.
   - A person decides in Flow with the context shown there (task context
     panel, round 5 of the designs).
   - The console asks for a fresh sign-in when the last one is older than
     `max_age_s` (OIDC `max_age`).
   - This also holds on a phone. The mobile task card opens Flow and shows
     no approve button in the list.
3. **`GET /api/v1/me/tasks`** returns `{"format", "tasks"}` for the caller,
   with due items first and then the newest:
   - runs waiting at an approval step, and runs in `needs_review`, when the
     caller may resolve them (`RESOLVE_REVIEW` on the run);
   - the caller's own runs in `needs_reauth`;
   - release slots the caller may decide. The rule is the same one
     `flow-control` applies (`refusal`): never the own work, one person one
     slot, a designation for data owner and data protection. This includes
     the data owner's later review of an express release.

   The endpoint needs no role. What it lists follows from the rights.
4. **Count and the one list** (FL-23, PLT-81; added with the console
   tasks): `GET /api/v1/me/tasks/summary` returns `{open, overdue,
   revision}` of the same list, cacheable privately for 20 s. The console
   shows the list of Flow, Data and Studio merged by `pk_tasks.collect()`
   in flow-api (`GET /auth/tasks`); a form step of an approval is the kind
   `run_form`.
5. **MCP.** `list_tasks` on the `use` surface returns the same answer. It
   still has no tool that decides (T-19).

## Consequences

- **Positive:**
  - Studio can merge Flow's items without knowing Flow's internals;
  - an item leaks no run data into a module that has no right to see it;
  - the separation of duties shows already in the list.
- **Negative:**
  - The list scans the newest 200 runs per state and the newest 200
    releases. An installation with more open items shows only those.
    Paging follows when the console needs it.
- **Open:**
  - Items for deputies (acting for another person, ADR 0058).
  - Directory follow-up tasks and recertification items for administrators.
  - Push of changes to Studio instead of polling (M4, with the signed event
    outbox, roadmap item 17).

## References

- Review panel item 8, decision C6
- ADR 0039, ADR 0048, ADR 0058, ADR 0059
- `docs/m3/studio-integration.md`
