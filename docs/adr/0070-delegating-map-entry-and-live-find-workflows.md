---
adr: 0070
title: One delegating map entry and a live find_workflows
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - integration
  - knowledge-map
supersedes: 0017
superseded_by: null
---

# ADR 0070: One delegating map entry and a live find_workflows

## Context

ADR 0017 (Proposed) planned a provider interface: the knowledge map would
fetch released workflows from Flow with its own service identity, cache them
and expire them (AR-23, SE-84, KM-07 to KM-09, GW-61 to GW-63). The review
panel (`docs/m3/review-panel.md`, conflict 3) found three problems with
that:

- the fetch path leaks workflow names to a principal that is not the caller;
- the map's visibility by realm roles does not match Flow's rights from
  folder bindings;
- it needs a map identity that reaches into Flow.

papaia Studio solves the same problem for apps with one delegating entry
(Studio ADR 0044). The client accepted the panel's recommendation (C2) on
2026-11-18.

## Decision

1. The knowledge map has **one static entry** for papaia Flow. It tells the
   caller to ask Flow's MCP surface (`find_workflows`) with the caller's own
   token. The entry text is author text and bounded (KM-P10, KM-P12 in
   `docs/upstream/`).
2. **`find_workflows`** in Flow answers live and with the caller's rights.
   Withdrawn or blocked workflows are gone at once, without any expiry
   period. The description search and the KM-11 labels (invocation path,
   asynchronous, approval step, input schema) follow in M4 (roadmap item 13).
3. The map **fetches nothing** from Flow. AR-23, SE-84, KM-07 to KM-10 and
   GW-61 to GW-63 are dropped; OP-112 and B-28 lose their subject.
4. Until the map accepts per-workflow service principals (C3; KM-P02,
   KM-P04 to KM-P07), a step that looks up knowledge is offered only in a
   `caller` section. The validator rule for this comes with "Wissen
   nachschlagen" v2 (roadmap item 6); built in ADR 0072.

## Consequences

- **Positive:**
  - no names leak;
  - Flow's own rights decide what a person sees;
  - one pattern for Studio apps and Flow workflows.
- **Negative:**
  - one more round trip for the caller;
  - the map's search does not rank individual workflows.

## References

- Review panel conflict 3, decisions C2 and C3
- ADR 0017 (superseded), ADR 0039
- Studio ADR 0044 (read only)

## Amendment (30.11.2026): the surface use is a catalog entry

Core 1.10.0 refuses `key_tools` of a knowledge source that are no operation
of the module's own `exposes:` section. The manifest therefore declares the
MCP surface `use` as the entry `flow.use` of kind `mcp`: address the way in
of flow-api that the core's proxy uses (`flow-api:8080`, path `/mcp/use`),
audience `flow`, identity `person`, and every fixed tool of the surface as an
operation, `find_workflows` among them. A tool server that persons use must
offer the kit's standard operations, so the surface gains `describe_access`
(which workflows the person may see and start) and `check_access` (for up to
100 workflows, whether the person has the right `read` or `start`), names and
rights only. The core derives the chat's tool server from the entry and names
it after its audience; the knowledge source names that server (`flow`) as its
target. The typed tools `start_<workflow>` of workflows with an `mcp` trigger
are not declared one by one; they start a run as `run_workflow` does.

## Amendment (15.12.2026): the standard operations in the form of the contract

The kit's conformance contract fixes the answers of the standard operations
(V-05), and the personal area discards anything else. `describe_access`
therefore answers exactly `{scopes, as_of}`, each scope exactly
`{resource_type, ids_or_pattern, rights}`; `check_access` takes
`resources: [{type, id}]` and a right out of `read`, `write`, `delete` and
answers exactly `{results}` with one `{type, id, allowed}` per asked resource
in the asked order, refusing more than 100. The resource type is `workflow`.
Flow's right to see a workflow is the contract right `read`; its right to
start one is `write`, since a start creates a run. Flow grants no `delete`
on this surface, so it is never held and never allowed. Workflows with the
same rights share one scope that lists their names, at most 500 names in all;
the answer carries no field beyond the contract to mark a cut list.
