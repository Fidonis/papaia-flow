---
adr: 0141
title: Release of catalog entries with four eyes
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - add-ons
  - governance
  - security
supersedes: null
superseded_by: null
---

# ADR 0141: Release of catalog entries with four eyes

> Amended by ADR 0186 on 2026-12-16: the exception for functions that write
> or send data from the class `confidential` up is gone; who releases
> follows `approvals.four_eyes` only. Run approvals (FLO-30) follow the
> setting too (ADR 0186, 2026-12-17).

## Context

ADR 0122 lets the administrator who installs an add-on approve its link
alone, with the switch `FLOW_LINK_APPROVE_AT_INSTALL` on by default under
`standard`, a ceiling for every action and event, and a second person
otherwise. The owner then decided the four-eyes rule of the platform
(E-18): one setting `approvals.four_eyes` (`on`/`off`) in the platform
catalog for every module, always `on` under `kritis`, default `off`
elsewhere, no setting of a module's own. With it on a second person
releases, never the one who asked; with it off one person releases and the
audit flags `selbstfreigabe: true`. Write functions from the class
`confidential` up need two persons whatever the setting says (sicherheit
§1.4, RE-30). The release at install ("Freigabe bei Installation", FL-20)
is off by default (FLO-58); switched on, it releases reads and keeps writes
above `internal` as proposals (FLO-58-A2).

## Decision

1. **Release at install is off by default.** `FLOW_LINK_APPROVE_AT_INSTALL`
   empty or `off`: an installation releases nothing, the entry stays a
   proposal (`switched_off`, FLO-58-A1). `on` is refused under `kritis` as
   before (`security_profile`).
2. **What the installation releases.** Reads and events up to the highest
   class they declare; a function that writes or sends (every effect but
   `read`) only up to `FLOW_LINK_INSTALL_MAX_CLASS` (default `internal`); no
   action that leaves the installation (ADR 0122, amendment). Otherwise the
   answer names `data_class:<name>` or `egress:<name>` and nothing changes.
3. **The four-eyes setting comes from the platform catalog.** flow-control
   reads `approvals.four_eyes` from the last valid state of
   `platform/services.json` (`platform_catalog.four_eyes_of`): `on`, a
   `security_profile` of `kritis`, or any value that is not `off` mean on;
   a catalog that is configured but has no valid state yet means on (fail
   closed). Without a platform catalog (stand-alone) the default `off`
   holds; `FLOW_SECURITY_PROFILE=kritis` is always on. Flow keeps no
   setting of its own.
4. **Who releases** (`link_install.second_person`): a second person is
   needed when four eyes are on (`four_eyes`) and, in every case, for each
   function that writes or sends data from `confidential` up or names no
   limit (`confidential_write:<name>`).
   - Needed and nobody asked yet: the caller is the first person. The
     registry keeps them with the digest of the pending declaration
     (`release_requested_by`, `release_requested_digest`, migration
     `0030_link_release_request.sql`), chains `link.release_requested`
     (digest, reasons, at install or not) and answers `pending: true`,
     `awaiting: second_person`, `requested_by`. Both routes ask: the
     installer (`install-approval`, `flow-admin`) and a reviewer
     (`decision`, `flow-reviewer`).
   - The person who asked, in any role: `FLOW-LINK-SAME-PERSON` (403) on
     `decision`; the installer who calls again keeps waiting.
   - Another person: the declaration is released; the chain names both
     (`persons`) and `selbstfreigabe: false`.
   - Not needed: one person releases; the chain flags `selbstfreigabe:
     true` (`link.released` on `decision`, `link.approved_at_install` at
     install, both with `persons`, `four_eyes` and `selbstfreigabe`).
   - A new proposal, a rejection and the release clear the request; a
     request for another digest counts for nothing.
5. **Unchanged**: the digest and the add-on version are compared under the
   row lock; the proposer (`file:`, `catalog:`) never decides; a person's
   suspension is lifted only by another person; resuming puts the approved
   declaration back without a new request. Run approvals (FLO-30) do not
   follow the setting.

## Rejected

- **A Flow setting for four eyes**: E-18 and OPS-18-A3 allow one setting
  only, the one in the platform catalog.
- **Taking the catalog's proposer as the first person**: a file is never a
  person (ADR 0068); with four eyes on two persons must act.
- **Refusing the first decision under four eyes** instead of recording it:
  the reviewer would have no way to start a release; asking is the first
  half of it.
- **Keeping the ceiling for reads and events**: FL-20 releases reads up to
  their highest class; the ceiling limits what writes.

## Consequences

- An installation that relied on the default `on` of ADR 0122 now keeps
  every new entry as a proposal until it switches the release on or a
  person releases it.
- One new migration (three nullable columns and one check), no new role,
  scope, client, network or volume, no new error code.
- `docs/operations/links.md`, `docs/operations/security-profile.md`,
  `CHANGELOG.md` and `docs/traceability.md` follow.

## Open

- The platform kit vendored at the time of this decision does not know
  `approvals.four_eyes` yet and refuses a catalog that carries it; Flow
  reads the field as soon as the kit with the setting is vendored (FLOW-044).
  Until then a valid catalog means off unless its profile is `kritis`.
- `papaia.audit/1` rows of that kit carry no detail: the flag
  `selbstfreigabe` is in the governance chain (origin record and export)
  and reaches the platform row with the kit of the setting (FLOW-044).
- The role `papaia-confirm` as second person, and `flow-admin` on the
  decision route, are not in Flow's role model; the decision route keeps
  `flow-reviewer` (FLOW-044, matrix).
- Release per function (FLO-58-A2 "dieser Teil bleibt Vorschlag", KE-30):
  the registry releases a declaration as a whole; a declaration with a
  write above the ceiling stays a proposal as a whole.
- The status page showing the setting in force (FLO-58-A2) belongs to the
  admin pages (FLOW-032).
