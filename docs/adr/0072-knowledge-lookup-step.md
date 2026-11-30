---
adr: 0072
title: Knowledge lookup in a workflow
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - knowledge-map
  - security
  - editor
supersedes: null
superseded_by: null
---

# ADR 0072: Knowledge lookup in a workflow

## Context

Roadmap item 6 of the review panel (`docs/m3/review-panel.md`) asks for
"Wissen nachschlagen" v2:

- topics from the map;
- abstention codes as branches;
- the run identity shown;
- pinned sources.

The client decided C3, C4 and C7 on 2026-11-18. ADR 0070 point 4 left the
validator rule open.

The map's MCP surface (papaia-knowledge-map @ `f62ec8c`, read only) offers:

- `list_topics`;
- `find_knowledge_source(need, domain, k)`. Its answer holds references to
  sources and their access paths, never content. When the map abstains,
  the answer carries `abstention: true` and `abstention_code`:
  - `no_match`: not available in the connected systems;
  - `no_match_unmapped`: try the listed servers;
- `report_outcome`.

The map accepts only person tokens. Per-workflow service principals are
proposed (KM-P04 to KM-P07) but not built.

## Decision

1. **Shape.** The editor block "Wissen nachschlagen" writes three things:
   - an `mcp@1` step to the map's `find_knowledge_source`, with `domain` set
     to a topic the author picks from `list_topics`;
   - an `mcp@1` step to the source the map named;
   - a `switch@1` on `abstention_code`. It has one branch per code
     (`no_match`: "nichts gefunden", `no_match_unmapped`: "nicht in der
     Karte") and a default branch for a hit. The author decides what each
     branch does; nothing is guessed.

   No new step type: the definition stays what the reviewer reads.
2. **Caller only (C3).**
   - An `mcp@1` step to a server the installation names as the map
     (`knowledge_servers`, default `KnowledgeMap`) is valid only in a
     section that runs with the caller's token: run identity `caller` and
     no enclosing block with another identity.
   - Otherwise the validator reports `FLOW-KNOWLEDGE-NEEDS-PERSON` (named
     `FLOW-KNOWLEDGE-CALLER-ONLY` until ADR 0155).
   - The setting `knowledge_service_principals` lifts the rule once the map
     accepts per-workflow service principals.
3. **No feedback from runs (C4).** A step that calls `report_outcome` on
   the map is refused with `FLOW-KNOWLEDGE-NO-FEEDBACK`. Feedback reaches
   the map offline.
4. **Pinned sources (C7).**
   - An `mcp@1` step whose `server` or `tool` is an expression needs
     `allow`: a list of literal `<server>/<tool>` entries
     (`FLOW-MCP-UNPINNED`).
   - At release, each entry becomes a capability in the lock file instead of
     the expression. A new source is therefore a change of behaviour: it
     needs a release, and an unregistered entry fails the release
     (`FLOW-REL-UNKNOWN-CAPABILITY`).
   - The map ranks only within this set.
5. **Run identity shown.** The block shows whose rights the lookup uses
   ("mit Ihren Rechten" or "mit den Rechten der startenden Person"). In a
   service section it is not offered.
6. **Topics at design time.** The editor reads `list_topics` with the
   author's token, and only when the author opens the topic list (opt-in,
   panel decision 4). A topic is stored as text in the definition. Nothing
   is cached for other authors.

## Condition for the MCP runtime

Flow plans `mcp@1` steps and checks them at release. No worker executes
them yet. The worker that executes them must check, before any call, that
the resolved `<server>/<tool>` is one of the step's `allow` entries.
Otherwise the step halts with `unapproved` and nothing is sent, as with T-40.
Executing `mcp@1` without this check is not allowed.

Met by ADR 0075 (2026-11-18): the check runs at the claim in flow-control
and again in the worker, comparing names under the provider-name rule.

## Consequences

- **Positive:**
  - a lookup never reaches the map under an identity the map does not trim;
  - the sources a run may reach are reviewed with the release;
  - an abstention is a visible branch, not an empty context for the next
    step.
- **Negative:**
  - R1 of the specification (inbox reply, service run) cannot look up
    knowledge until the map ships service principals. The validator says so
    (`test_r1_is_rejected_for_the_approver_block_and_the_map_calls`).
- **Open:**
  - The services pass the validator defaults. Installation settings for
    `knowledge_servers` and `knowledge_service_principals` follow with the
    MCP runtime.

## References

- Review panel item 6, decisions C3, C4, C7
- ADR 0010, ADR 0066, ADR 0070
- `docs/upstream/km-p04-service-caller-type.md` to `km-p07-provenance-and-owner-approval.md`
