---
adr: 0015
title: Decisions with external effect only by an authenticated person
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - approvals
  - security
supersedes: null
superseded_by: null
---

# 0015. Decisions with external effect only by an authenticated person

## Context

Machine events must not approve actions with external effect (E6).

## Decision

- Approvals with external effect are taken only by a signed-in person.
- The "checked pass-through" for machine events uses a deterministic, approved validator, only for writes to approved connections, never for sending outwards or for LLM-derived values.

## Consequences

- **Positive**: clear accountability.
- **Negative**: approval tasks for document-derived values (bulk approval possible).

## References

- Specification: E6; 1.8; 3.7
