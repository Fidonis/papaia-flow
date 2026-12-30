---
adr: 0196
title: Run tokens for catalog entries follow the confirmed pairings
status: Accepted
date: 2026-12-18
deciders:
  - WilhelmSebastian
tags:
  - security
  - links
  - suite
supersedes: []
superseded_by: null
---

# ADR 0196: Run tokens for catalog entries follow the confirmed pairings

> Amends ADR 0056 (who receives a token: the installation lists the OIDC
> resources) and ADR 0123 points 2 and 3 (an action as the person needs a
> resource of run tokens). Takes up the first open point of ADR 0136
> (token for the audience of the entry). Requirements SE-93, OP-108;
> Fidonis/papaia-flow#67.
>
> Amended by ADR 0198 on 2026-12-19: the link bridge checks the target of a
> run token inside the installation (the TLS bridge of the search server)
> against the platform CA; without it the step fails with a TLS error before
> the token is sent.
>
> Amended by ADR 0227 on 2026-12-30: a REST operation of a catalog link
> runs only as a person; point 5 (a service run with a token the identity
> provider allows) holds for tool calls only.

## Context

A step of an action with `identity: person` forwards the run's token. Flow
obtains one only for a provider the installation lists in
`FLOW_OIDC_RESOURCES` (`provider=audience`, ADR 0056); for any other provider
flow-control refuses the step before anything is sent (`link_token`,
`FLOW-LINK-NO-RUN-TOKEN`, ADR 0123).

Since ADR 0136 the links of the stack come from the platform catalog. A tool
server that serves persons, for example the search over the collections of
the knowledge base, becomes a link within 60 s of its installation, and a
person approves its actions. Its steps still failed with
`FLOW-LINK-NO-RUN-TOKEN` until an operator also typed the entry into
`FLOW_OIDC_RESOURCES` and restarted Flow. The installation had already
decided the same question elsewhere: the identity provider lets
`flow-engine` exchange a token for an audience only where the core confirmed
a pairing `flow-engine` → audience (exchange rights of the platform). The
setting was a second, hand-kept copy of that decision.

The catalog contract describes the field for it: `azp` of an entry, the
caller clients approved for its audience, "rendered from approvals, never
from manifests". An add-on cannot write it; only the core renders it.

## Decision

1. **A confirmed pairing makes a run-token target.** flow-control derives
   the targets from the platform catalog it already reads
   (`FLOW_PLATFORM_CATALOG`, ADR 0136). An entry is a target when it
   - declares operations (an entry without actions needs no token),
   - serves persons (`identity` contains `person`),
   - names an `audience` that is none of Flow's own (`flow`,
     `papaia-flow-use`, `papaia-flow-me`), and
   - names the exchanging client of Flow in `azp`: `FLOW_IDP_CLIENT_ID`,
     `flow-engine` by default.

   The target is the link of the entry (its name as in ADR 0136 rule 2)
   with the entry's `audience`. Entries whose ids share a link name give no
   target.
2. **The setting stays as explicit override.** `FLOW_OIDC_RESOURCES` is read
   as before and wins for every provider it names, also over a target of the
   catalog with another audience. It is the only source without a catalog
   (the standalone edition, providers that are no link).
3. **Fail closed.** No catalog, a catalog that was never valid, an entry
   without `azp`, or an `azp` without Flow's client: no target, and the step
   fails with `FLOW-LINK-NO-RUN-TOKEN` before anything is sent, as before.
   `FLOW_OIDC_TOKEN_EXCHANGE=off` (ADR 0140) derives no target at all; only
   the setting is read then, and its resources stay closed for persons.
4. **Live, without a restart.** The targets follow the catalog reader: each
   use looks at the file (size, time, inode) and derives again only when it
   changed. A new pairing reaches Flow with the next render of the catalog;
   a revoked one leaves it the same way. A file that is not valid keeps the
   last valid state (ADR 0136 rule 9).
5. **The identity provider still decides.** The target only says that Flow
   asks for a token. The exchange is checked by the realm on every step
   (pairing, one audience, ADR 0056); the target checks the person's rights
   on every call. A service run gets a token for a derived target only when
   the client of its service identity may obtain the audience (ADR 0123
   point 2); otherwise the identity provider refuses the token and the step
   gets no call, as for any refused token (ADR 0056).
6. **Nothing else changes.** Trust (`external` gets no person token), the
   identity match of the run, the declared accounts (ADR 0169), the context
   assertion, the test runs (ADR 0179) and the order of the link refusals
   (ADR 0123 point 3) stay as they are; they now consult the combined
   targets.

## Consequences

- A tool server of a core profile or an add-on that serves persons works in a
  workflow as soon as its pairing with `flow-engine` is confirmed and its
  actions are approved; no setting of Flow names it.
- The core must render `azp` of an entry from the confirmed pairings of its
  audience, and propose the pairings Flow needs (for the knowledge base:
  `flow-engine` → `mcp-qdrant`, effect `r`). Until it does, every catalog
  entry stays without a target and the override is the way. Proposal:
  [CORE-P08](../upstream/core-p08-approved-callers-in-the-catalog.md).
- flow-control logs the set of derived targets (link names only) when it
  changes.

## Alternatives considered

- **Every entry that declares `identity: person` is a target.** Rejected:
  an add-on would make itself a resource of person tokens by its own
  declaration, which ADR 0056 rules out. Only the installation's decision
  counts.
- **Flow reads the pairings file of the core.** Rejected: it is the core's
  configuration, not a contract; Flow would depend on its format and see the
  pairings of every other client. The catalog is the one source in the stack
  (ADR 0136).
- **Asking the identity provider which audiences `flow-engine` may obtain.**
  Rejected: it needs an administrative right on the realm Flow must not
  hold (ADR 0129).

## References

- ADR 0056, ADR 0123, ADR 0129, ADR 0136, ADR 0140, ADR 0169, ADR 0179
- Catalog contract of the platform, entry field `azp`
