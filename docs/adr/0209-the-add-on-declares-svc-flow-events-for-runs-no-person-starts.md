---
adr: 0209
title: The add-on declares svc-flow-events for runs no person starts
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - addon
  - identity
  - service-accounts
supersedes: null
superseded_by: null
---

# ADR 0209: The add-on declares svc-flow-events for runs no person starts

> Amended by ADR 0239 on 2027-01-01: a second account may name an audience of
> a module that admits it (first open point); `svc-flow-events` stays without
> one.

> Follows ADR 0169 and ADR 0207: without a declared account the add-on
> received webhooks, but no workflow could run on them.

## Context

A run that no person starts (a webhook of a sender, a schedule, an event)
acts as a service account (ADR 0133); the validator refuses such a trigger
under `run_as: caller` (`FLOW-IDENTITY-SERVICE-REQUIRED`) and a schedule or
event without an account (`FLOW-SCHEDULE-NO-SA`, `FLOW-EVENT-NO-SA`).

In the add-on Flow accepts only the accounts its manifest declares under
`exposes[].service_accounts` (ADR 0169, `FLOW_MANIFEST`). The manifest
declared one account, `svc-flow-notify`, which reads notification
preferences for Flow itself and is reserved: no workflow runs as it
(ADR 0153). So every submission of a workflow with `webhook/receive@1`,
`schedule/cron@1` or a provider event ended in
`FLOW-SERVICE-ACCOUNT-UNDECLARED`. The way ADR 0169 left open, an operator
adding accounts to the manifest, does not hold: the core installs the
manifest of the bundle, and the next update of the bundle replaces it.

The core's realm sync creates a declared account only when the naming
register of the platform kit lists its name for the declaring module
(`tools/lib/realm_sync.py`, refusal at the sync). The register lists
`svc-flow-events` for `papaia-flow`; it is the account the engine already
names for runs started by events of add-ons (`EVENTS_ACCOUNT`, ADR 0133) and
the account of the templates S2 and S4.

## Decision

1. **One declared account for runs no person starts.** The manifest
   declares `svc-flow-events` next to `svc-flow-notify`: purpose "Runs
   started by webhooks, schedules and events", `credential:
   private_key_jwt`, `effects: [read, write, send, delete]` (what its runs
   may do through connections; a record at the account, not a right).
2. **No realm role, no audience.** `roles: []`, `audiences: []`,
   `realm_management_roles: []`. The account's rights come from Flow: the
   rights `use` and `assign` per account and environment (ADR 0152), and
   the approved connections its workflows name, which carry their own
   credentials. A step whose provider needs a token of a platform module
   (an audience) as this account gets none and is refused, as for any
   undeclared audience.
3. **The same responsible persons.** Owner and deputy are the persons of
   `PAPAIA_FLOW_NOTIFY_OWNER` and `PAPAIA_FLOW_NOTIFY_DEPUTY`, whose
   questions now name both accounts. The keys keep their names, so an
   installation keeps its answers; the core refuses owner equal to deputy.
4. **No key for flow-control.** The realm sync creates the key pair of the
   account in the core's configuration directory; the add-on mounts it
   nowhere, since no step asks Keycloak for a token of this account in this
   change (decision 2).

## Alternatives

- **A new name `svc-flow-automation`.** Clearer for a reader, but not in
  the naming register: the realm sync refuses it until the platform kit
  lists it, a release of the kit and of the core. `svc-flow-events` is
  registered, already the engine's account for events, and its purpose
  covers webhooks and schedules.
- **Accounts per installation.** The core has no installation-level
  addition to `exposes[].service_accounts` that survives an update of the
  bundle: the realm sync reads the manifests of the active add-ons only.
  Open as a request to the core (see Open).
- **Owner and deputy of their own.** Two more questions need two lines in
  the bundle's environment template; the persons responsible for Flow's
  accounts are the same in the installations known so far.

## Consequences

- Workflows with `webhook/receive@1`, `schedule/cron@1` and provider events
  can be submitted and run in the add-on; an administrator grants the right
  `use` on `svc-flow-events` to authors and `assign` to the persons who fill
  the slot `service_account` of a release.
- The realm sync creates the client `svc-flow-events` on the next start
  after the update; an installation without the update keeps refusing such
  workflows.
- Proven on core 1.14.0 with the add-on: a release with an HMAC hook under
  `svc-flow-events` (reviewer, data owner, service account), a signed post
  to `https://hooks.<domain>/hooks/<path>?quelle=…` answered `202`, the run
  `succeeded` as `service`/`svc-flow-events` with `data.body` and
  `data.query`; a wrong or missing signature `401`, the same delivery id
  again `202` without a second run.
- Both accounts have the same owner and deputy until the core offers
  questions or additions of its own per installation for an account: a
  new question needs a line in the bundle's environment template, and the
  answers of installed bundles keep their keys. A change of the persons
  applies to both accounts at once.
- A static test keeps at least one declared account that is not reserved,
  so the add-on cannot lose its service runs again unnoticed.

## Open

- Steps against platform modules (MCP audiences) as `svc-flow-events`:
  declared audiences and the key for flow-control, once a workflow needs
  them.
- An installation-level addition of service accounts in the core, for
  installations that need more than one account with separate owners.
