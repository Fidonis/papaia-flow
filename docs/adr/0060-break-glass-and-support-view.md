---
adr: 0060
title: Break-glass in Flow and the support view
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - identity
  - access
  - security
supersedes: null
superseded_by: null
---

# ADR 0060: Break-glass in Flow and the support view

> Amended by ADR 0205 on 2026-12-16: payloads need a confirmation; while
> `approvals.four_eyes` is on (always under `kritis`) it comes from a second
> person, while it is off the activating person may give it, flagged
> `selbstfreigabe`.

## Context

SE-27 asks that break-glass is activated in Flow, not by the realm role
alone; for payloads by a second person without exception; limited in time
(P-12, 4 h), with a reason, and reported to ISB, DPO and works council over a
channel outside the reach of the Flow administrators. SE-55 lets the folder
role `support` open payloads of service and owner runs of its folder: per
data class (default up to `personal`, above only after a documented decision
of DPO and works council), per case with a reason, limited in time (P-13,
60 min), logged and in a monthly report. SE-63 sends re-identification
through break-glass. T-35 refuses break-glass for payloads by the
administrator alone and a support view without a reason or in a foreign
folder.

## Decision

- **Activation** (`flow_access.breakglass`): a person with the realm role
  `flow-breakglass` activates with a reason for 1 to 240 minutes; one active
  activation per person; a service identity or a deputy cannot activate. The
  access model (`BREAKGLASS_RULES`, ADR 0042) grants nothing without an
  active row; the principal carries the activation.
- **Second person for payloads**: another person with `flow-admin` or
  `flow-breakglass` confirms with a reason; the activating person never
  confirms. Without confirmation break-glass sees metadata, switches and
  cancels, but no payload. flow-admin cannot activate (T-35).
- **Out-of-band notice**: `breakglass.activated` and
  `breakglass.payload_confirmed` enter the governance chain with
  `notify: [isb, dpo, works_council]`. The chain is exported continuously to
  the SIEM file outside the database (OP-73) and anchored (P-25); the
  installation routes these entries to the three recipients. Persons are
  pseudonymised in the export; free-text reasons stay in Flow and are not
  exported.
- **Installation-wide kill switches** (`global`, `provider:<name>`,
  `capability:<name>`) only under break-glass; flow-control checks the
  activation again. The global switch of a restore hold (ADR 0047) is only
  released by `flow-restore release`.
- **Support view** (`flow_access.support_views`): `POST
  /runs/{id}/support-view` with a reason opens the payload of one service or
  owner run of the folder for 60 minutes, if the run's data class (from the
  definition the run was started from; unknown counts as the highest class)
  is at most `FLOW_SUPPORT_MAX_CLASS` (default `personal`; above only with
  `FLOW_SUPPORT_DECISION` naming the decision, else flow-api does not start).
  The support role sees the metadata of the service runs it may open.
- **Logging**: each support view opening (`support.view_opened`) and each
  payload shown through break-glass or a support view
  (`breakglass.payload_viewed`, `support.payload_viewed`) enters the chain.
  `GET /support-views?month=YYYY-MM` is the monthly report for auditors.
- Both times of a row come from one instant, so the database checks of P-12
  and P-13 hold exactly.

## Consequences

- The positive cases of `flow-breakglass` and of `support` in the rights
  matrix are tested over API and CLI.
- Delivery of the notice to the three recipients depends on the SIEM rule of
  the installation; Flow cannot prove the delivery. Mail or chat delivery
  follows with the notifications of M3/M4.
- The host command for an IdP outage (pause and block, no export) belongs to
  the installation tooling and is not part of this decision.
