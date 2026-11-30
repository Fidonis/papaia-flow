---
adr: 0164
title: Workflows in the platform inventory
status: Accepted
date: 2026-11-23
deciders:
  - WilhelmSebastian
tags:
  - governance
  - api
supersedes: []
superseded_by: null
---

# ADR 0164: Workflows in the platform inventory

> Flow's part of the inventory of work objects in `papaia.inventory/1`
> (FL-36, GV-17; OPS-24). Builds on ADR 0156 (library and shares),
> ADR 0114 (versions), ADR 0048 (releases with approval) and ADR 0061
> (person directory).

## Context

The platform lists every app, workflow, metric and event rule in one
inventory with owner, approval, sharing, catalog entries, highest data class,
service accounts, last use and state, so that nothing is built in the dark.
The schema `inventory.v1.schema.json` and the contract `inventory.md` come
from the kit. Flow already holds every fact in its stores: the deployments
with their capability list, the releases with their decisions, the versions,
the shares and the person directory. What it lacked was the export in the
platform format.

## Decision

1. **Pure builder.** `papaia_flow_services.inventory` turns the facts of one
   workflow into one item (`id` `flow:workflow:<name>`, `kind` `workflow`,
   `module` `flow`) and the items into one document: sorted by id, Flow as
   the one source asked (`erreichbar`), checksum over the canonical JSON
   without `checksum`. The document is checked against the schema of the
   kit before it leaves; a document that fails is a defect and is not
   served.
2. **Fields.**
   - `owner_sub`: who saved the first deployment (as the library shows it).
   - `state`: from the library status: draft, in review and rejected are
     `entwurf`, approved is `freigegeben`, active is `aktiv`, archived is
     `stillgelegt`.
   - `version`: the human version of the newest deployment, `draft` while it
     has none.
   - `approver_sub`, `approved_at`: the newest approving decision of a
     release that was approved. Until Flow has its own confirmation step
     ("Weiter nötig"), the newest approval is also `confirmed_at`.
   - `shared_with`: the group names and the number of persons of the shares
     in force on the workflow or a folder above it. A group is named by its
     IdP path without the leading slash, levels joined by dots, in lower case
     (`/sales/team` is `sales.team`).
   - `catalog_entries`: from the capability list
     (`tool:<provider>/<capability>:<effect>`), one entry per provider with
     its operations and the widest effect (delete, send, write, check, read).
   - `max_data_class`: `spec.data_class`; a definition that cannot be read
     counts as the highest class.
   - `service_accounts`: the account of `run_as` in mode `service`, once per
     provider it calls (the audience of its tokens), else with the audience
     `papaia-flow`.
   - `last_used_at`: the day of the newest run; a test run is no run.
3. **Flags.** `owner_inactive` when the person directory has the owner as
   not active (leaver, GV-19); `deputy_missing` when a tool or a connection
   of the workflow writes, sends or deletes, since Flow keeps no deputy per
   workflow yet; `unused_180d` when an active workflow has not run for more
   than 180 days; `confirmation_due` when an active workflow that writes,
   sends or deletes was last approved more than 12 months ago.
4. **No content.** No description, no step, no condition, no input, no
   output: only the names of providers and operations.
5. **Route.** `GET /api/v1/inventory` with the action `audit`
   (`flow-auditor`, `flow-admin`), checked on every request; no query
   string. It writes nothing and leaves no entry in the governance chain.

## Consequences

- **Positive**: the facts come from the same stores the library and the
  releases use; there is no second copy that can age.
- **Positive**: the schema check of the kit runs on every answer.
- **Negative**: the collection by the manager over the suite PKI
  (`GET /internal/inventory`, service mTLS) and the manager page are not
  part of this decision; they follow with the manager view.
- **Negative**: the 12-month and 180-day periods are fixed until an
  operator setting exists; the per-role data class ceiling
  (`class_above_role`) and a deputy per workflow follow with GV-18 and GV-20.

## Alternatives considered

- **A table of its own for the inventory**: rejected; it would be a second
  copy of facts Flow already keeps and could fall behind (GV-17).
- **Leaving out objects that fail the schema**: rejected; an object that
  silently disappears from the inventory is worse than an error.

## References

- Kit contract `inventory.md`, schema `inventory.v1.schema.json`.
- ADR 0048, ADR 0061, ADR 0114, ADR 0156.
