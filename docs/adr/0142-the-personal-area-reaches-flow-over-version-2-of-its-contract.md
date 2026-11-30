---
adr: 0142
title: The personal area reaches Flow over version 2 of its contract
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - api
  - notifications
  - access
  - data-protection
supersedes: null
superseded_by: null
---

# ADR 0142: The personal area reaches Flow over version 2 of its contract

## Context

ADR 0124 serves the personal settings of a person over version 1 of the
contract of the settings area. The platform moved to version 2 (D-08, kit
schema `me-contract.v2`, kit suite `me-v2`): address and audience come from
an entry of kind `me` in `exposes`, every write carries an `Idempotency-Key`
and answers an `operation_id`, errors carry the contract's code in `code`,
the data part names categories with a deletion mode, a purpose and a
retention, and the export needs a fresh sign-in from the data class
`personal` upwards (FL-28, FLO-41, PLT-57). Every module with an entry of
kind `me` runs the kit suite `me-v2` against its API.

## Decision

- The manifest declares `personal_settings:` with `api: 2` and
  `exposes: flow.me`; the entry `flow.me` (kind `me`, identity `[person]`,
  audience `flow`) names flow-api on 8444 with the base
  `/api/v1/me/settings`. The key `endpoint` of version 1 is gone.
- The routes of ADR 0124 stay at their paths and answer in version 2:
  `contract: 2`; `PUT {base}/{group}` needs `If-Match` and an
  `Idempotency-Key` and answers `settings_write_result` with the `ETag`
  header; items of a collection come as a page (`limit` 1 to 100,
  `page_token`, `q`) without Flow's field `role`; create, end and renew
  answer `item_write_result`. Every answer of these routes, errors included,
  has `Cache-Control: no-store`; errors are `application/problem+json` in
  the shape `$defs/error` with Flow's own code in `module_code`.
- The group `deputies` carries the role `delegation`.
- The data part names seven categories. The person deletes the
  notifications sent to them (`notifications`, mode `self`,
  `POST /api/v1/me/data/notifications/erase`, fresh sign-in, empty body).
  Runs, decisions, deputies, permissions, settings and records have mode
  `none`: they go after the periods of the installation (ADR 0088, ADR 0087)
  and the summary says so per category. A request through the data
  protection officer stays open for all of them (ADR 0087).
- The deletion and its receipt are one transaction in flow-control: the
  deliveries of the person go, and the governance entry
  `person.notifications_erased` keeps the receipt id, the operation id and
  the count. The block protocol copies the entry (SE-66), so a restore of an
  older database deletes the deliveries again. The platform audit names the
  effect `delete`.
- Every settings write leaves one governance entry `me.settings_replaced`
  (object `me_group`, the group) with the changed keys and the operation id,
  never values; in the stack it is one row of the platform audit with the
  correlation id of the request.
- The export needs a sign-in at most 300 s old (`step_up_required`).
- The kit `me-v2` suite runs in the tests against flow-api over ASGI with
  tokens of the test issuer (`tests/test_me_v2.py`); the services depend on
  kit 0.1.3.

## Consequences

- **Positive**: the personal area reads and writes Flow with the same
  client as every other module; a retried write has no second effect and
  the same receipt; the person can delete their notifications themselves.
- **Negative**: clients of version 1 of these routes (the recorded answers
  under `tests/golden/personal-settings`) change with it; the personal area
  replays the new recordings.
- **Neutral**: the entry `person.notifications_erased` names the person in
  the block protocol, like the actor of every other entry there; the
  deliveries themselves are gone.

## Alternatives considered

- **Version 2 under a new base path beside version 1** — two APIs for one
  declaration; the manifest can declare only one, so version 1 would have
  no consumer.
- **Mode `request` for runs** — a registered request needs a store and a
  view for the data protection officer that Flow does not have yet; the
  request through the officer (ADR 0087) covers it today.
- **The kit's file journal of deletions** — needs the backup target and the
  key of the platform volumes, which belong to the operation of the stack;
  the block protocol already re-applies deletions after a restore.

## References

- ADR 0087, ADR 0088, ADR 0113, ADR 0124, ADR 0132
- Kit: `contract/me-contract.md`, `contract/conformance.md` (`me-v2`)
