---
adr: 0151
title: The review of the own version follows the four-eyes setting
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - governance
  - releases
  - security
supersedes: null
superseded_by: null
---

# ADR 0151: The review of the own version follows the four-eyes setting

> Amended by ADR 0186 on 2026-12-16: no reason besides the four-eyes setting
> keeps the author from deciding the own version (no `confidential_write`,
> no `untrusted_origin`), and the designated slots follow the setting too.
> Since 2026-12-17 run approvals (FLO-30) follow it as well (ADR 0186).

## Context

ADR 0048 fixed the separation of duties of a release (SE-12): no author in
the diff and not the submitter decides any slot, for every installation and
every profile. The owner then decided the four-eyes rule of the platform
(E-18, Ä-52, Ä-54): one setting `approvals.four_eyes` (`on`/`off`) in the
platform catalog for every module, always `on` under `kritis`, default `off`
elsewhere, no setting of a module's own and no rule that depends on the size
of the installation. With it on the author never reviews the own version
(FLO-07-A1, also as `flow-admin`; API 403, the task is missing); with it off
the author with `flow-reviewer` or `flow-admin` reviews it and the audit
flags `selbstfreigabe: true` (FLO-07-A3, OPS-18-A4). Write functions from the
class `confidential` up keep the second person in both cases (sicherheit
§1.4). Run approvals (FLO-30) never follow the setting. ADR 0141 applied the
setting to the release of catalog entries and left three points to this
decision: the kit that knows the setting, the flag in the platform row, and
`flow-admin` on the decision route.

## Decision

1. **Kit 0.1.5.** The services take papaia-kit 0.1.5 (the reproducible build
   of the release cut). Its catalog reader accepts `approvals.four_eyes`,
   which the core always publishes (CORE-026), and refuses the earlier field
   `single_admin_exception`. flow-control reads the setting with the kit
   helper `four_eyes_required` from the last valid state of the catalog: on
   in every profile but `standard`, on for anything but exactly `off`, on
   while there is no valid state. Without a platform catalog (stand-alone)
   the default `off` holds; `FLOW_SECURITY_PROFILE=kritis` is always on.
2. **Who reviews the own version** (`papaia_flow_release.approval`):
   `second_person` names why the review of the own version needs a second
   person: `four_eyes`, `confidential_write` (a tool or connection capability
   that writes or sends, with the data class `confidential` or above, or
   none, in the order of SE-50) and `untrusted_origin` (ADR 0114).
   `self_review` decides an author's decision:
   - only the reviewer slot, only in the author's own name: a designated slot
     (`data_owner`, `dpo`, `works_council`) and a deputy acting for an author
     stay `FLOW-ACCESS-OWN-WORK`;
   - four eyes on: `FLOW-REVIEW-SELF` (403), the module alias of
     `PK-REVIEW-SELF`, with the fixed text of UXA-P06;
   - four eyes off but another reason: `FLOW-ACCESS-OWN-WORK` (the kit never
     uses `PK-REVIEW-SELF` while the setting is off);
   - otherwise the author decides the reviewer slot; every other rule of the
     slot (taken, same person, LLM gate) still applies.
   "Author" is the submitter and every author in the diff (SE-12 a), compared
   on `person_id`.
3. **flow-control decides, flow-api shows.** flow-control checks every
   decision in the transaction that locks the release, with the setting it
   read itself. The decision route of flow-api checks role and folder and
   leaves the caller's own work in their own name to flow-control. flow-control
   records the value in force in `flow_api.four_eyes` when it changes
   (migration `0033_four_eyes.sql`, chain entry `four_eyes.followed` with the
   old and the new value); flow-api has `SELECT` on it and reads `on` while
   nothing is recorded. The task list leaves the own version out unless the
   record says off and nothing else needs a second person ("Schaltfläche
   fehlt").
4. **Audit.** `release.decided` carries `four_eyes` and `selbstfreigabe`.
   The release shows each decision with `selbstfreigabe` ("selbst geprüft").
   In the stack the platform row of a chain entry with `selbstfreigabe: true`
   carries `detail: {"selbstfreigabe": true}` (papaia.audit/1 1.4.0, allowed
   rows only); this also flags `link.released` and `link.approved_at_install`
   of ADR 0141. No other detail leaves the chain.
5. **Rights matrix.** `approve_release` gains `flow-admin` as owner of the
   folder (FL-06: "durch die Autorin mit Rolle `flow-reviewer` oder
   `flow-admin`"). The matrix still refuses the own work; only the reviewer
   slot of the caller's own version goes to flow-control.
6. **Unchanged.** Run approvals (FLO-30, ADR 0077) read neither a role nor the
   setting. Level G (`self`), adoption (cosmetic change), the confirmation of
   a promotion and the approvals of lookup tables, publisher keys, providers,
   connections and settings keep their own rules.

## Rejected

- **A Flow setting or environment variable for four eyes**: E-18 and
  OPS-18-A3 allow the one setting of the platform catalog only.
- **Mounting the catalog into flow-api**: a second reader and a new mount
  for one value; the record is read-only for flow-api and decides nothing.
- **Asking flow-control on every task listing**: the task list would depend
  on the command channel.
- **`FLOW-REVIEW-SELF` for every refused own review**: the kit reserves the
  code for four eyes on; off, the remaining reasons are the separation of
  duties.
- **Self-review in the designated slots**: a data owner, a data protection
  officer or the works council reviews someone else's work (SE-12).

## Consequences

- An installation without a platform catalog (stand-alone, `standard`) lets
  an author with `flow-reviewer` or `flow-admin` review the own version of
  level T, and the reviewer slot of H and K. Who wants two persons there runs
  the profile `kritis`.
- `flow-admin` sees release tasks of folders it owns and may decide the
  reviewer slot of someone else's version.
- One migration, one new error code (`FLOW-REVIEW-SELF`), one chain action
  (`four_eyes.followed`); no new client, scope, role, network or volume.
- `docs/operations/security-profile.md`, `CHANGELOG.md` and
  `docs/traceability.md` follow.

## Open

- The role `papaia-confirm` as second person (Ä-52) is not in Flow's role
  model (E-27).
- The console has no review page yet; the fixed text and the "selbst
  geprüft" badge come with it (FL-06, FLOW-032).
