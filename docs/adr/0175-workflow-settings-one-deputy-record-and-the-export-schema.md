---
adr: 0175
title: The workflow settings group, one deputy record with a period and the export schema
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - personal-area
  - identity
  - access
supersedes: []
superseded_by: null
---

# ADR 0175: The workflow settings group, one deputy record with a period and the export schema

> The personal area gets the group "Abläufe" (start page greeting, default
> folder), stored once per person and written by both the personal area and
> Flow's own route. The deputy of a person is one record held by Flow with a
> start and an end; Flow lists the person's approvals to the deputy within
> that period only, and Studio reads the record over
> `GET /api/v1/deputies/{sub}`. The own export has a JSON Schema in the
> repository.

## Context

FL-28 asks for a group "Abläufe" with the start page greeting and the
default folder in the personal area (FLO-41-A1: a change in Me works in
Flow, a change in Flow shows in Me). FLO-41-A5 and N-08 ask for one deputy
record for Studio and Flow, held by Flow (RE-31, Me MF-17), with "Von" and
"Bis"; the deputy sees the task within the period and not outside.
ME-10-A5 asks for a format description (JSON Schema) of every export file
of a module in the module's repository.

Flow already holds one active delegation per person and environment
(ADR 0058, ADR 0086), named and renewed through the personal area
(ADR 0142). It had no start: a delegation was in force from its creation.
A deputy decided with `on_behalf_of` but did not find the delegator's
approvals in the task list.

## Decision

- **Group `workflows`** (title "Abläufe"): `greeting` (boolean, default
  true) and `default_folder` (choice, runtime options: the folders of the
  person's own bindings; `null` for none). One row per person in
  `flow_api.person_settings`; flow-api reads and writes it for the person
  of the token only (grant `SELECT, INSERT, UPDATE`, no delete). The
  revision is the entity tag of the group; `PUT` under `If-Match` replaces
  it, Flow's own `PUT /api/v1/me/workflow-settings` changes some keys. Each
  write with a change is one entry `me.settings_replaced` with the changed
  keys, never values. The row is part of the own export
  (`workflow_settings`, category `settings`) and goes with the erasure of
  the person.
- **One deputy record with a period**: `flow_access.delegations` gets
  `valid_from` (default now, existing rows: their creation; constraint
  `valid_from < until`). The item of the collection `deputies` carries
  `from` (a day from today on; today means now) beside `until`. A deputy is
  in force from `valid_from` up to `until`: acting for the delegator, the
  notification of deputies and the deputy of a release slot now check the
  start too. A renewal keeps a start that lies ahead.
- **Tasks of the delegator**: `GET /me/tasks` lists to the deputy the open
  approvals assigned to the delegator by name, in the folder of the record,
  while it is in force; the item says "Vertretung:" and carries
  `ref.on_behalf_of`. While four eyes are on, a run the deputy or the
  delegator started is not listed (FL-16, ADR 0205). Approvals assigned through groups are not listed: the
  groups of the delegator are known at their own sign-in only.
- **Studio reads the record**: `GET /api/v1/deputies/{sub}` with a person
  token (audience `flow`) answers `{deputy_sub, until}` of the deputy in
  force today, only to the person and to their deputy; every other caller,
  a person without a deputy and a malformed id get the same `404`. A
  service identity gets `403`. Each answer is one entry `deputy.read`.
- **Export schema**: `contract/flow-personal-export.v1.schema.json`
  (JSON Schema 2020-12) describes `flow-personal-data.json`: the head and
  every part with its rows, closed (`additionalProperties: false`). A test
  validates the export against it, so a new column fails until the schema
  names it. The notification rows of the export are now JSON-ready like the
  other parts.

## Consequences

- **Positive**: one place for the deputy of a person in Flow and Studio; a
  deputy period can be entered ahead of an absence; the deputy finds the
  work in the task list; the export format is checked on every test run.
- **Negative**: Studio still keeps its own deputy records until it reads
  this route; that change is Studio's. Approvals assigned through a group
  are not listed to the deputy.
- **Neutral**: the console shows no greeting setting of its own yet; it
  reads the value over the route.
- **Changed**: `default_folder` now offers the folders the person may
  create workflows in, group bindings included, never the root; see
  ADR 0210.

## Alternatives considered

- **A second, person-wide deputy table beside the delegations**: two
  records for the same fact, the opposite of N-08.
- **Storing the group through a command of flow-control**: no secret and no
  run is involved; a direct write of flow-api with a narrow grant is the
  smaller right.
- **Answering every caller of `/deputies/{sub}`**: tells anyone who stands
  in for whom.

## References

- ADR 0058, ADR 0086, ADR 0124, ADR 0126, ADR 0142
- FL-28; FLO-41-A1, A4, A5; N-08; PLT-57; ME-10-A5
