---
adr: 0019
title: Dependency policy: license allowlist, copyleft exceptions per ADR
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - dependencies
  - license
supersedes: null
superseded_by: null
---

# 0019. Dependency policy: license allowlist, copyleft exceptions per ADR

## Context

Every dependency must be license-compatible with MIT distribution (4.7).

## Decision

- `license-allowlist.toml` is the allowlist (OS-50); `scripts/check_licenses.py` checks all Python dependencies including transitive ones (OS-51, C4-03); unknown or empty licenses fail.
- Weak copyleft (MPL-2.0, EPL-2.0, LGPL) only unmodified, dynamically linked and with an ADR; build/test tools may use it.
- GPL/AGPL only as standalone build or test tool listed in the allowlist, never in an artefact.
- Exception granted here: `certifi` (MPL-2.0), the CA bundle used by HTTP clients, unmodified.

## Consequences

- **Positive**: automated, reviewable.
- **Negative**: metadata quality varies; ambiguous packages need a verified entry.

## References

- Specification: 4.7; OS-50, OS-51, OS-63; C4-03
