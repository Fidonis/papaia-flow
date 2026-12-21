---
adr: 0152
title: Steps act as the person or a service account a second person assigns
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - runs
  - releases
supersedes: null
superseded_by: null
---

# ADR 0152: Steps act as the person or a service account a second person assigns

> Amended by ADR 0205 on 2026-12-16: the slot `service_account` is filled by
> a person who may assign the account; while `approvals.four_eyes` is off
> that person may be an author of the version.

> Builds on ADR 0056 (per-step tokens), ADR 0133 (named identity of a run) and
> ADR 0137 (delegation `flow.run`).

## Context

Every run acts as a named person or as a declared service account
`svc-flow-<purpose>` (ADR 0133), and each step of a person run redeems the
delegation of that person (ADR 0137). Three things were still open (FL-14,
FL-15; FLO-27):

- Any author could name any service account in `run_as`; the account is a
  lever on the rights of its client at the IdP, and nobody but the author
  looked at that choice (FLO-27-A4, FLO-27-A5).
- A step's token was checked for one audience and no administration role,
  but not against the identity the run record names (FLO-27-A2, FLO-27-A6).
- A refusal by the target system ended the run with a bare error class, not
  with a plain message (FLO-27-A3).

## Decision

1. **Rights on a service account.** `flow_access.service_account_rights`
   (migration `0013_service_account_rights.sql`) holds two kinds of right per
   account and environment:
   - `use`: a person, an IdP group or a service identity may name the account
     in `run_as` of a draft or a release;
   - `assign`: a named person approves a release that names the account.
   `flow-admin` grants and revokes them (`POST /service-accounts/{account}/rights`,
   `POST /service-account-rights/{id}/revoke`, `GET .../rights`), like the
   rights of use of connections. Each change is a governance entry
   (`service_account_right.granted` / `.revoked`, both naming the account,
   right, subject and environment) and so one `papaia.audit/1` row
   `role_changed`.
2. **Choosing.** `GET /service-accounts` lists the accounts of the caller's
   rights of use in the environment of the API; the editor offers only
   those. Saving a draft, submitting a release, and activating alone (self
   approval, adoption) with an account outside that list is 403
   `FLOW-SERVICE-ACCOUNT-NOT-ALLOWED`. flow-control repeats the check for
   submission and lone activation against the list of usable accounts that
   flow-api loaded from `flow_access` for the authenticated caller and sends
   with the command, as with the rights of use of connections; it does not
   read the rights itself. `flow-admin` is no exception. Activating
   an approved release (operator) does not ask the operator's right: the
   approval decided about the account.
3. **Second person.** A release whose definition names an account gets the
   slot `service_account` (migration `0032_service_account_slot.sql`) and
   loses `self`; a change of behaviour that names one is never activated by
   one person alone, whatever its level. The slot is filled only by a person
   with `assign` for that account in that environment, never by the
   submitter or an author (SE-12). A promotion keeps the slot: the account is
   assigned again in each environment. An open slot is escalated like the
   reviewer slot (ADR 0059). Such a release takes no express path (SE-56 d):
   flow-api and flow-control refuse the submission with
   `FLOW-RELEASE-EXPRESS-NOT-ALLOWED`, and the express outcome still needs
   the slot `service_account`, since a late decision is open to the data
   owner only.
4. **Per-step token bound to the run record.** flow-control hands the run's
   `(identity_kind, subject)` to the step credentials. A `caller` step of a
   service run, or a `service` step whose `run_as.identity` differs from the
   run's account, gets no token (`identity`). A person step's token must
   name the run's person: always with the delegation configured, and
   without it whenever the token names a subject; a service
   token must be issued to the account itself (`azp`/`client_id`). Together
   with ADR 0056 every call carries exactly one audience, no administration
   role, and the person or account of the run. Nothing is passed through: a
   person token is always the exchange of an own token of `flow-engine`, a
   service token a client credentials grant of the account.
5. **Refusal by the target.** An answer of class `forbidden`, or HTTP 403
   from a provider, ends the step with `FLOW-TARGET-FORBIDDEN` ("Keine
   Berechtigung im Zielsystem." / "No permission in the target system.");
   the class is final, so the step is not repeated, and no other identity is
   tried. A target that answers "not found" to someone without the right
   gives the run exactly that answer.

## Consequences

- Every service workflow of an installation needs rights of use for its
  authors and an assigner per account and environment before its next
  release. Rights are granted by `flow-admin`; until then such releases stay
  submitted.
- Releases of service workflows have one slot more; the release view,
  escalation and evidence show it.
- New error codes `FLOW-SERVICE-ACCOUNT-NOT-ALLOWED` (403) and
  `FLOW-TARGET-FORBIDDEN`, de/en.

## Open

- The editor field "Weitere Einstellungen › Identität" of the console reads
  `GET /service-accounts`; the console is not part of this change.
- The CLI has no command for the rights yet; the API is the way in.
- The criteria on a running stack (P19, P20 against Paperless and Qdrant MCP
  with a real IdP) belong to the joint tests; here they are covered by
  module-level stand-ins (`test_person_or_service_steps.py`).
