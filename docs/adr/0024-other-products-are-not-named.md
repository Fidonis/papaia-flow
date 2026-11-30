---
adr: 0024
title: Other workflow products are not named in the repository
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - governance
  - clean-room
supersedes: null
superseded_by: null
---

## Context

The clean-room rules forbid any use of the source material of other workflow
products. The working specification also lists an optional import helper for
the export format of one such product (SOLL) and a CLI command named after it.
Naming another product in code, documentation or commit history invites claims
of imitation and adds nothing that papaia Flow needs.

## Decision

- No other workflow product is named anywhere in this repository or its
  history. `scripts/check_foreign_marks.py` rejects the name of the protected
  product in any file content and path (C4-04).
- The optional import helper is not built in this repository and not in 1.0.
  If it is wanted later, it lives as a separate tool outside this repository
  after legal review (part 4, OS-20).
- No clean-room declarations are collected (superseded by ADR 0037).

## Consequences

The CLI has no import command for foreign formats. Interoperability claims are
not made. The requirement row for the import helper is marked "not in 1.0".
