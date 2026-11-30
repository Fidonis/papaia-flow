---
adr: 0007
title: Definition format: YAML with JSON Schema, deployment digest, v1beta
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - format
supersedes: null
superseded_by: null
---

# 0007. Definition format: YAML with JSON Schema, deployment digest, v1beta

## Context

Workflow definitions must be reviewable as text, editable in the graphical editor and approved by digest (SE-11, SE-56).

## Decision

- Definitions are block-structured YAML validated by a JSON Schema (`v1beta` until 1.0).
- Anchors, aliases and duplicate keys are rejected. A canonical form yields the deployment digest; the behaviour digest excludes comments, descriptions and layout (SE-56 a).
- Comments survive graphical editing (to be confirmed by spike (d)).

## Consequences

- **Positive**: diffable, reviewable, tool-friendly.
- **Negative**: round-trip with comments needs a document model, not plain parsing.

## References

- Specification: E2; GV-13; FA-21; SE-11; SE-56; M0 (d)

## Spike result (M0)

Spike (d), record [MP-d](../m0/MP-d.md), 2026-11-16, corpus of 15 files with 152
comments: rendering the whole `yaml` Document after an edit keeps the digest but
re-attaches comments (4 of 15 files) and touches lines outside the edited block
(33 of 46 edits). Locating nodes through the Document (CST source offsets) and
writing text patches keeps digest and every comment attachment and changes only
the edited block (46 of 46 edits). Consequence for this ADR: the editor and every
tool that writes definitions patch the source text and never re-render the
whole file; comment attachment needs a written rule in the format
specification (the spike used its own, see MP-d). Canonical form as used in the
spike: strict parse, core types without timestamps, JSON with sorted keys, no
whitespace, UTF-8, SHA-256.

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
