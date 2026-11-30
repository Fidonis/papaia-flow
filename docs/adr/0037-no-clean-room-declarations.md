---
adr: 0037
title: No clean-room declarations are collected
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - governance
supersedes: null
superseded_by: null
---

## Context

The working specification asks every contributor to sign a clean-room and
prior-knowledge declaration (OS-10, OS-11) and lets the commit check (C4-02)
reject authors without one.

## Decision

The client decided not to collect such declarations. The commit check verifies
only the sign-off (C4-01), the allowed address domain and the rights grant to
Fidonis GmbH (C4-02). The clean-room working rules in `docs/clean-room.md` and the
automated checks for foreign material stay in force.

## Consequences

The rights register holds no declaration field. Requirements OS-10 and OS-11
are marked "not adopted" in the traceability matrix.
