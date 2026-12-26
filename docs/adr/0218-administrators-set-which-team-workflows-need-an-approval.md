---
adr: 0218
title: Administrators set which team workflows need an approval
status: Accepted
date: 2026-12-26
deciders:
  - WilhelmSebastian
tags:
  - governance
  - releases
supersedes: []
superseded_by: null
---

# ADR 0218: Administrators set which team workflows need an approval

> Amends ADR 0048 and ADR 0050 for level T. Leaves ADR 0114, ADR 0152 and
> ADR 0205 as they are.

## Context

A version of a workflow needs the approvals of its level: none for G, a
reviewer for T, more for H and K (ADR 0048). Small installations use team
workflows without personal or confidential data and have nobody to review
them; they asked to use such workflows without an approval. Others want
every version reviewed. The setting `approvals.four_eyes` of the platform
(ADR 0205) decides whether the author may review the own version. It does
not say whether a review is needed at all.

## Decision

1. An installation keeps one document of approval rules. Without a stored
   document the fixed rules of the levels hold, exactly as before.
2. In this version the document has one choice: level T is approved before
   use (the default) or needs no approval. G stays without an approval; H
   and K stay approved before use. A document that states anything else is
   refused, so no setting looks stored while it has no effect.
3. "No approval" for T never holds for a version of an untrusted origin
   (ADR 0114), for one that names a service account (ADR 0152), or for one
   that needs a further slot such as the works council. Such a version is
   approved before use.
4. A version that needs no approval by the rules carries the slot `self`
   like a version of level G and keeps its level T. Its author puts it live
   on every path that does so for level G.
5. The rules have a version that counts their changes. A release stores the
   version of the rules it was prepared with. Changed rules count from the
   next version of a workflow; running versions keep running.
6. flow-admin sets the rules through flow-control, and the change is
   recorded in the governance chain with the choice before and after.
   flow-admin and auditors read them.
7. The rules never reach an approval step inside a running workflow, the
   gate of language models, or the four-eyes setting.
8. A stored document that this version of Flow cannot read counts as the
   default. The fixed rules ask for at least as much as any document.

## Consequences

- An installation that stores nothing sees no change.
- With the choice "no approval", a team workflow without the facts of point 3
  goes live without a second person. The level and the rules version on the
  release show afterwards why.
- Who approves a level (persons, groups, roles) and the settings page follow
  in later changes on this document.
