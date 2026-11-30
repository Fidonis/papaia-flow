---
adr: 0013
title: RBAC roles, folder bindings and separation of duties
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - rbac
  - security
supersedes: null
superseded_by: null
---

# 0013. RBAC roles, folder bindings and separation of duties

## Context

Rights must be explainable and separable between authors, reviewers and operators (E5).

## Decision

- Eight realm roles: `flow-user`, `flow-author`, `flow-reviewer`, `flow-operator`, `flow-auditor`, `flow-admin`, `flow-breakglass`, `flow-deployer`, plus the marker `flow-service-identity`.
- A right exists only from realm role (capability) and folder binding (scope); groups come from the `kc_groups` claim.
- Separation of duties compares the IdP person attribute `person_id`, not `sub`; every behaviour change needs an approval.

## Consequences

- **Positive**: matrix-testable (SE-10).
- **Negative**: more configuration than a flat role model.

## References

- Specification: E5; 3.3; SE-10 to SE-14, SE-56
