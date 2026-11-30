---
adr: 0023
title: Keep the working specification out of version control
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - governance
supersedes: null
superseded_by: null
---

# 0023. Keep the working specification out of version control

## Context

The requirement specification under `docs/spec/` is a German working draft with internal notes, legal assessments and review records. The repository is intended to be published (MIT). The specification must stay unchanged during implementation. Publishing the drafts is not reversible.

## Decision

- `docs/spec/` stays in the working tree but is excluded from version control (local exclude, not `.gitignore`, so the exclusion itself reveals nothing about the content).
- The repository references requirements only by their IDs (OS-nn, SE-nn, AR-nn, ...). `docs/traceability.md` maps IDs to tests and commits.
- Whether and in which form the specification is published is decided by the client.

## Consequences

- **Positive**: nothing irreversible is published; the drafts stay unchanged.
- **Negative**: a fresh clone does not contain the specification; reviewers need it separately.

## References

- Requirement IDs, their tests and commits: `docs/traceability.md`

## Decision record

Accepted on 2026-11-16 by the client: the specification stays out of the repository.
