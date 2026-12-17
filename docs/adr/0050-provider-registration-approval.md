---
adr: 0050
title: Provider registrations over the API are approved by a second person
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - governance
supersedes: null
superseded_by: null
---

> Amended by ADR 0186 on 2026-12-16: the registering person approves the
> registration while `approvals.four_eyes` is off (flagged
> `selbstfreigabe`); a second person approves it while the setting is on.

## Context

Part 3.3 has two rows for providers: `flow-admin` registers a provider,
`flow-reviewer` approves the registration. Until WP8 a registration over the
API was accepted at once, so a single administrator could bring a new
endpoint into the call path of every workflow that uses the provider's
actions or triggers.

## Decision

* A registration over the API (`POST /providers`, `flow provider register`)
  stores the provider in state `proposed` with the registering person
  (`registered_by`, the `person_id`).
* A reviewer decides with `POST /providers/{name}/decision` (`flow provider
  approve|reject NAME --reason`): `accepted` or `rejected`. The registering
  person never decides (`FLOW-PROVIDER-SAME-PERSON`); there is nothing to
  decide outside `proposed` (`FLOW-PROVIDER-NOT-PROPOSED`). Decision, actor,
  time and reason are stored with the provider and chained as
  `provider.decided` (requested, done or failed).
* Every registration over the API, also of a known name with the same
  manifest, starts again at `proposed`: manifest, endpoint, trust and signing
  keys are approved together. Until a reviewer approves, the provider gets
  no work: no trigger lease (as before, only `accepted` providers are
  leased), no activation (blocked capability `provider:<name>:proposed`) and,
  new, no action call — the worker protocol hands out no target for a
  provider that is not `accepted`, the step fails with `unknown_provider`.
* Providers shipped with the installation (`FLOW_SHIPPED_PROVIDERS`) are
  registered by `flow-control` at start and are accepted with the
  installation; their endpoint is part of the installation configuration.

## Consequences

* Changing the endpoint of a provider over the API stops its calls until a
  reviewer approves the change. That is intended: the endpoint is where the
  data goes.
* The matrix row `approve_provider` is tested over API and CLI.
* The `flow-api` database role reads the new columns; writes stay with
  `flow-control`.
