---
adr: 0112
title: Example phrases on a trigger and the digest in the list of exposed workflows
status: Proposed
date: 2026-11-19
deciders:
  - WilhelmSebastian
tags:
  - definition
  - api
  - chat
supersedes: null
superseded_by: null
---

# ADR 0112: Example phrases on a trigger and the digest in the list of exposed workflows

## Context

ADR 0092 lists every active workflow with an `mcp@1` trigger to the callers
who may see and start it, as a typed tool and under
`GET /api/v1/exposed/workflows`. A chat client that offers these workflows to
a person has two gaps:

- It finds a workflow only by title and description. Neither says what a
  person would type to ask for it, and a title is written for a list, not for
  a sentence.
- It cannot tell that a workflow changed after it showed it. A person who
  confirms a start confirms what was shown; a release in between swaps what
  starts.

Both gaps are the same for any client of this list. Nothing here is specific
to one client.

## Decision

1. **`examples` on a trigger.** A trigger may carry `examples`: at most 12
   distinct phrases of 1 to 80 characters, what a person would say to start
   the workflow. The field is part of the definition and therefore of the
   release: changing it needs a new release like any other change a caller
   relies on.
2. **The list carries them.** Every entry of `GET /api/v1/exposed/workflows`
   has `examples` (an empty list if the trigger names none) and `digest`, the
   digest of the active deployment.
3. **Unchanged.** The typed tools, their names and their arguments stay as in
   ADR 0092. Flow does not match phrases itself; `find_workflows` (ADR 0091)
   keeps its own ranking. The start still resolves the active deployment by
   name.

## Consequences

- **Positive:**
  - The author of a workflow says how people ask for it, in the editor's
    language, next to title and input.
  - A client can pin what it showed and refuse to start something else.
- **Negative:**
  - Phrases are text of the author. A client that gives them to a language
    model must treat them as foreign content.
  - The start does not take the digest yet: a client compares before the
    start, and a release between that comparison and the start is still
    possible. Closing this needs an optional `digest` in the start request.
- **Not built:** an editor form for `examples`; hints for document types.

## References

- FA-11; ADR 0091, ADR 0092
