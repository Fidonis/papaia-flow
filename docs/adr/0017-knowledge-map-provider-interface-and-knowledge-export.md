---
adr: 0017
title: Knowledge map: provider interface and knowledge export
status: Superseded
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - integration
supersedes: null
superseded_by: 0070
---

# 0017. Knowledge map: provider interface and knowledge export

> Superseded by ADR 0070 on 2026-11-18 (review panel decision C2).

## Context

The papAIa knowledge map should list approved workflows (E9).

## Decision

- A static entry plus a provider interface over which the knowledge map fetches approved workflows from Flow (GW-61 to GW-64).
- Service identities appear only as their own role-trimmed principal; the required changes to the knowledge map are proposed under `docs/upstream/` (KM-01 to KM-15).

## Consequences

- **Positive**: the map stays the single discovery point.
- **Negative**: depends on changes in another repository.

## References

- Specification: E9; AR-23, SE-84, KM-07; OP-112
