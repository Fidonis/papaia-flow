---
adr: 0018
title: Delivery as Core profile flow, operating classes S and M, Helm
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - deployment
supersedes: null
superseded_by: null
---

# 0018. Delivery as Core profile flow, operating classes S and M, Helm

## Context

Flow ships with papAIa (E10).

## Decision

- Core profile `flow` from 1.0; Keycloak as broker is mandatory.
- Operating classes S (single node) and M (warm standby, `flow-control` active/passive). Full high availability only on Kubernetes; the Helm chart is built and tested from 1.0.

## Consequences

- **Positive**: same install path as other modules.
- **Negative**: on Compose, Keycloak, proxy and VM remain single points of failure.

## References

- Specification: E10; 2.1; 2.5; OP-116
