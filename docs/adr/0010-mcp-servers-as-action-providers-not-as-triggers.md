---
adr: 0010
title: MCP servers as action providers, not as triggers
status: Proposed
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - providers
  - mcp
supersedes: null
superseded_by: null
---

# 0010. MCP servers as action providers, not as triggers

## Context

MCP servers expose tools; they have no subscription model that fits the trigger side of the contract.

## Decision

- Every MCP server can be registered as an action provider; its tool list yields the capability hash.
- MCP servers are not used as triggers.

## Consequences

- **Positive**: reuse of existing MCP servers.
- **Negative**: triggers need a separate provider.

## References

- Specification: 0.2a; E3
