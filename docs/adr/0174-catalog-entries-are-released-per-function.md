---
adr: 0174
title: Catalog entries are released per function
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - add-ons
  - governance
  - security
supersedes: []
superseded_by: null
---

# ADR 0174: Catalog entries are released per function

> Amended by ADR 0205 on 2026-12-16: the release per function names
> `four_eyes` as its only reason for a second person;
> `confidential_write:<name>` is gone.

> A release of a catalog entry names the functions it covers. The release
> at install releases every function the policy allows and keeps the rest
> a proposal; a second person releases exactly the functions the first one
> asked for. The settings page shows the four-eyes setting and the release
> at install in force, and the review page marks a self-review "selbst
> geprüft". Closes the open points of ADR 0141 on the release per function
> and the status page, and the badge left open by ADR 0151.

## Context

ADR 0141 released a declaration as a whole: one write above the ceiling of
the installation kept every function a proposal, although FLO-58-A2 (KE-30)
says "dieser Teil bleibt Vorschlag". The request of a first person was bound
to the digest of the declaration only. The console showed neither the
four-eyes setting nor the release at install (FLO-58-A2, "Status-Seite zeigt
die geltende Einstellung"), and the review page did not mark a decision the
author took while four eyes were off (FLO-07-A3, OPS-18-A4).

## Decision

1. **A function is the unit of a release.** A function is an action of the
   declaration with all its versions, named as declared. Its state follows
   from the row: `released` when the link is active and the approved
   declaration has the same entries, `requested` when the request of a
   first person names it, else `proposed`. `GET /links/{addon}` lists
   `functions` with name, title, effect, data class and state.
2. **What a release puts in force.** Released functions take the entries of
   the pending declaration; every other function keeps what an earlier
   release approved of it (ADR 0115), and events go with the release. While
   a function is still proposed the link stays pending with the digest of
   the whole declaration to decide; once none is left the pending
   declaration is in force as a whole.
3. **The decision names the functions.** `POST /links/{addon}/decision`
   takes `functions` (one to 64 distinct names, only with `approve`); absent
   means every function still proposed. A name that is not declared is
   `FLOW-API-INVALID-REQUEST`, a function already released
   `FLOW-LINK-NOT-PROPOSED`. Unknown fields are refused. The command line
   has `flow link approve --function NAME` (repeatable, not with
   `--at-install`).
4. **Who releases, per request.** The second person is needed for the
   functions named, as in ADR 0141 (`four_eyes`, `confidential_write:<name>`
   of those functions). The request stores the functions
   (`release_requested_functions`, migration
   `0043_link_release_per_function.sql`); a second, other person who names
   the same functions releases them with both persons in the chain; one who
   names others asks anew and becomes the first person of those. The person
   who asked, naming the same functions, gets `FLOW-LINK-SAME-PERSON` (403)
   in every role.
5. **The release at install per function.** A reason with a function
   (`data_class:<name>`, `egress:<name>`) keeps that function a proposal and
   releases the others; `kritis`, `switched_off` and `suspended` keep the
   whole entry. The answer and `link.approved_at_install` name `functions`
   and `kept`; `link.released` and `link.release_requested` name the
   functions too.
6. **The settings in force on the settings page.** flow-control records the
   release at install beside the four-eyes setting in `flow_api.four_eyes`
   (column `release_at_install`, chain entry `release_at_install.followed`
   with old and new value). `GET /admin/settings` answers `approvals` with
   `four_eyes` (on while nothing is recorded) and `release_at_install` (off
   while nothing is recorded); the console shows both under "Freigaben".
   flow-api reads what flow-control follows and keeps no setting of its own.
7. **"selbst geprüft" on the review page.** The decisions of a release are
   listed with their person and time; one taken by an author carries the
   badge "selbst geprüft" from `selbstfreigabe` of the answer.

## Rejected

- **Releasing per function without storing the functions of a request**: a
  second person could then release more than the first one saw.
- **Keeping the old approval of a changed function out of force while the
  rest is released**: ADR 0115 keeps what a person approved until the new
  declaration of it is decided.
- **A page of its own for catalog entries in the console**: the decision
  needs `flow-reviewer`, the install dialog is the Manager's; the API and the
  command line carry the release, the settings page the setting.

## Consequences

- An installation with the switch on now releases the reads of an entry
  whose write is above the ceiling at once; the write stays a proposal.
- One migration (one column on `flow_api.links`, one on
  `flow_api.four_eyes`), one chain action (`release_at_install.followed`);
  no new client, scope, role, network, volume or error code.
- `docs/operations/links.md`, `CHANGELOG.md` and `docs/traceability.md`
  follow.

## Open

- The role `papaia-confirm` as second person (Ä-52) is not in Flow's role
  model (E-27).
