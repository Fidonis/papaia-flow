---
adr: 0091
title: find_workflows v2 in the find contract shared with Studio
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - mcp
  - knowledge-map
  - suite
supersedes: null
superseded_by: null
---

# ADR 0091: find_workflows v2 in the find contract shared with Studio

## Context

ADR 0070 gave the knowledge map one delegating entry for Flow. The caller
asks Flow's `find_workflows` with their own token. In M3 the tool matched
only a part of the name and returned name and folder.

Review-panel roadmap item 13 asks for two things:

- a v2 with a contract shared with Studio's `find_apps`;
- the KM-11 labels: invocation path, asynchronous, approval step and input
  schema.

Studio's `find_apps` (builder MCP server, read only here) takes:

- `purpose`, 3 to 500 characters after white space is collapsed;
- `limit`, 1 to 25.

It answers `{items, legacy_tools, note}`. Every item has `name`, `purpose`,
`team`, `tier`, `link` and `score`.

## Decision

1. **Shared contract `papaia.find/1`.**
   - Input: `purpose` and `limit` with Studio's bounds; the default limit
     is 10.
   - Output: `{format, items, note}`.
   - Every item carries the shared core: `name`, `purpose`, `team`, `link`
     and `score` (0 to 1, three decimals).
   - A module adds its own fields next to the core. A client that knows only
     the core ignores them.
2. **Flow's items.**
   - `name` is the workflow name, which `run_workflow` takes.
   - `purpose` is `metadata.description`.
   - `team` is the folder.
   - `title` and `labels` are the author's metadata.
   - `link` is `null`, because no person-facing page of a workflow exists
     yet.
   - The KM-11 labels:
     - `invocation`: the trigger types;
     - `asynchronous`: always `true`, because a run is started and then read;
     - `approval_step`: true for an `approval` step at any depth;
     - `input_schema`: of the first trigger among `mcp`, `manual`, `api` and
       `form` that has one.
   - `may_start`: whether the caller may start the workflow.
3. **Rights before content.** Only active workflows in folders the caller
   may see are described at all. A workflow outside them is neither scored
   nor named. Nothing internal is returned: no digests, no run identity and
   no author.
4. **Scoring.**
   - The score is the share of the purpose's words (three letters or more)
     that occur in the name, title, description or labels.
   - A word matches by its stem: at least four letters, the word minus two
     letters. So plurals, inflected forms and parts of German compound words
     are found ("Freigabe" finds "Bestellfreigabe").
   - Workflows without a hit are left out.
   - This is deliberately simple and deterministic. A semantic search would
     need a model call with run data around it, which the map entry must not
     have.
5. **Surfaces.**
   - REST: `GET /api/v1/find/workflows?purpose=&limit=`. It sits under its
     own path, so no workflow name can shadow it.
   - MCP surface `use`: tool `find_workflows`, read-only.
   - The v1 argument `query` is gone. MCP clients read the tool list at every
     connection.

## Consequences

- **Positive:**
  - One answer shape for "does this exist already" across Studio and Flow.
  - The chat client can start a hit directly with its input schema.
- **Negative:**
  - The search finds words, not meaning.
  - Studio does not send `format` yet. The proposal is STUDIO-P03 in
    `docs/upstream/`.

## References

- Review panel roadmap item 13; KM-11
- ADR 0039, ADR 0070
- Studio ADR 0044 (read only)
