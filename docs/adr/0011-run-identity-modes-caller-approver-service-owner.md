---
adr: 0011
title: Run identity modes caller, approver, service, owner
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
supersedes: null
superseded_by: null
---

# 0011. Run identity modes caller, approver, service, owner

## Context

A run acts on behalf of someone. Person tokens are short-lived; waiting runs outlive them (E4).

## Decision

- `caller` and `approver` sections run only for short periods within the remaining lifetime of the person's token (P-05, P-06); the subject token is not renewed.
- Everything that waits runs as `service` (own Keycloak account per workflow or identity group); `owner` is an exception with a renewable authorisation (P-07).
- Fallback if spike (b) fails: `caller` only for synchronous single sections; `approver` and `owner` not in 1.0.

## Consequences

- **Positive**: least privilege per section; no long-lived person tokens.
- **Negative**: long chat-started flows switch to `service` after a short `caller` section.

## Spike result (M0)

Measured in spike (b), record [MP-b](../m0/MP-b.md), 2026-11-16, Keycloak
26.7.0 with default lifetimes. Status stays Proposed.

- **Section rule works as decided.** `flow-control` starts a `caller` step only
  if it ends within min(subject `exp`, hand-over + 600 s) with a 5 s margin;
  otherwise the run ends in `needs_reauth` and open steps, also `service`, are
  cancelled. 1000 runs: no caller step after subject `exp`, no silent switch to
  `service` (T-24, T-74). The IdP does not enforce this (see ADR 0012).
- **`needs_reauth` (P-32) not shown.** With a synthetic remaining lifetime at
  hand-over, uniform on [0, 300) s (no LibreChat in the spike): short caller
  section then `service` 14.8 %, three caller steps 35.8 % (500 runs each).
  The share equals the mass of the remaining lifetime below the section
  length: 0 % for the short cut when at least 60 s remain. Decision on the
  fallback needs the real distribution from LibreChat (part 5.6).
- **Proposed design rule.** Hand-over only if the remaining lifetime covers
  the declared caller section plus margin; otherwise a fresh person token
  first, else `needs_reauth` at submission. Templates keep caller sections
  short; the validator hints at caller sections above 300 s and rejects
  sections above 600 s or waiting caller steps (T-74).
- **RR2: yes.** Keycloak 26.7.0 exchanges an access token obtained by
  refreshing an offline session after all online sessions of the person were
  logged out. Nothing in RR2 requires dropping `owner`.

## References

- Specification: E4; SE-15, SE-19, SE-39; P-05; M0 (b)

## Decision record

Accepted on 2026-11-16 by the client with the fallback of part 3 (SE-39 d) in force: `caller` only for synchronous single sections, `approver` and `owner` not offered. Reason: spike (b) formally met the abort criterion P-32 with a synthetic lifetime distribution. The fallback is lifted only after a measurement on the real LibreChat token path shows P-32 is met.
