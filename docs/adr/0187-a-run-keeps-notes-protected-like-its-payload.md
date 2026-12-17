---
adr: 0187
title: A run keeps notes protected like its payload
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - runs
  - privacy
supersedes: null
superseded_by: null
---

# ADR 0187: A run keeps notes protected like its payload

> Builds on ADR 0088 (retention of run data) and the payload view of
> `guard.payload_view`. Changes neither.

## Context

People look for runs by what they were about: the order number, the
customer, the file name. The run list searches by workflow, state, error
class, key and time, not by content. Showing parts of the input in the list
would bypass the payload view.

## Decision

1. **Notes are declared in the definition.** `spec.notes` maps at most 10
   names (the pattern of step ids) to a template (AR-46) over `trigger` and
   `steps`. Notes are part of the behaviour digest.
2. **Written when the run ends.** The planner renders the notes once, when the
   walk ends in any outcome, over the steps that ran; a template that fails
   or reads a step that did not run gives no note. A value is text of at most
   200 characters, cut beyond.
3. **Notes are payload.** They are kept in `flow_exec.runs.notes` and follow
   the payload: the same view (`payload_view`: full shows them, redacted
   shows their shape, withheld shows nothing), the same data class, the same
   retention and erasure (ADR 0088), and a restricted run withholds them.
4. **Search only for those who may see them.** `GET /runs?note=<name>:<text>`
   finds runs whose note starts with the text (case ignored), and only among runs whose
   payload the caller sees in full; other runs are never matched, so a search
   tells nothing about runs the caller may not read.
5. **The run page** shows the notes where the payload view allows; the run
   list searches by them. The console sets them under "Weitere
   Einstellungen", one `name = template` per line.

## Consequences

* "Bestellung 4711" is one search instead of opening runs one by one.
* Notes cost one database migration (`flow_exec.runs.notes jsonb`) and no
  new rights.

## Alternatives considered

* **Notes set by a step.** Rejected: a step in every branch, and notes of a
  failed run would depend on where it failed.
* **Free search in the payload.** Rejected: an index over all payload, and
  every search would touch data the caller may not see.
