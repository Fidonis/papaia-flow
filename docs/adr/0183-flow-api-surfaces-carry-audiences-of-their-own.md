---
adr: 0183
title: flow-api's catalog entries carry audiences of their own
status: Accepted
date: 2026-12-01
deciders:
  - marko-boehm
tags:
  - security
  - identity
  - suite
supersedes: []
superseded_by: null
---

# ADR 0183: flow-api's catalog entries carry audiences of their own

> Amends ADR 0124 (personal area), ADR 0130 (catalog entry for other modules)
> and ADR 0142 (contract v2 of the personal area). Requirements PLT-12,
> PLT-54, FLO-35; the platform kit's naming rule for audiences
> (`papaia-<module>[-<surface>]`).

## Context

The bundle declared three catalog entries with the audience `flow`:
`flow.runs` (kind `rest`) on the module relay `flow-module-relay`, and
`flow.use` (kind `mcp`, the MCP surface `use` of the chat) and `flow.me`
(kind `me`, the module API of the personal area) on `flow-api`. Core 1.10.0
refuses `papaia-ctl addon install` of such a bundle: two servers under one
audience are never valid (PLT-54, the core's duplicate-server check), and the
relay and flow-api are two servers.

The relay has to keep `flow`. The assistant, Studio, the personal area's
task list, the delegations held at `flow-engine` and the release pairings
reach Flow through the relay with tokens for `flow` (ADR 0127, ADR 0173), and
the console and the standalone edition know no other audience.

With one audience for everything, the chat's token, which the core maps to
the audience of every MCP surface the chat may call, also opened the routes
of the personal area and every route behind the relay, and the personal
area's token opened the chat's tools.

## Decision

1. **The relay keeps `flow`** for `flow.runs`; nothing changes for the
   modules that use it.
2. **flow-api's entries get audiences of their own**, after the kit's naming
   rule: `flow.use` has `papaia-flow-use`, `flow.me` has `papaia-flow-me`
   (scopes `aud-papaia-flow-use`, `aud-papaia-flow-me`). Both are
   bearer-only resource servers of the platform kit's naming register; the
   core's realm sync creates them. Flow's own setup of a realm
   (standalone) never does.
3. **flow-api checks the audience per surface.** `flow` fits every route as
   before. `papaia-flow-use` fits the MCP surface `use` (`/mcp/use`) only,
   `papaia-flow-me` the routes of the personal area's contract
   (`/api/v1/me/settings`, `/api/v1/me/data/…`, `/api/v1/me/delegations`)
   only; on any other route a token that carries no other audience of Flow
   answers `401` (`FLOW-API-UNAUTHENTICATED`, "token for another surface").
   The verifier accepts the two audiences besides its own and names the
   accepted ones (`Principal.audiences`); flow-api decides per route.
4. **A run started on the surface `use`** hands the token over to the
   subject vault of flow-control as before; the vault verifies it with the
   same audiences. Flow still never exchanges a token of another client again
   (MN-07), so nothing changes for the steps of such a run.
5. **The knowledge source** names its target by the catalog id `flow.use`,
   which names that entry whatever its audience.
6. **Flow's own entries** are no link of Flow whichever of its three
   audiences they carry (`platform_catalog.offered`).

## Consequences

- The bundle installs next to the relay; the core needs no change of its
  code, only the register snapshot of the platform kit with the two names.
- Pairings change: the personal area exchanges for `papaia-flow-me`
  (`papaia-me` → `papaia-flow-me`, effects r, w, d) instead of `flow`; the
  assistant offers Flow's tools with a token for `papaia-flow-use`
  (`assist-gate` → `papaia-flow-use`, effects r, w) besides its pairing for
  the relay (`assist-gate` → `flow`). The chat needs no pairing: the core
  maps `papaia-flow-use` into its tokens.
- The chat's token opens the MCP surface `use` and nothing else of Flow; the
  personal area's token opens its own routes and no tool.
- No migration: no released core has run Flow with the old audiences.
- The standalone edition is unchanged; it knows `flow` only.
