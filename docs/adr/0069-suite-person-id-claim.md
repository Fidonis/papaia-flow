---
adr: 0069
title: One stable person_id claim for the suite
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - suite
supersedes: null
superseded_by: null
---

# ADR 0069: One stable person_id claim for the suite

## Context

Flow separates duties by `person_id`, never by `sub` (SE-12 b, ADR 0042):
the author of a release must not approve it, and "eigene" runs are the runs
of the same person. The directory reconciliation (ADR 0061) keys persons by
`person_id` and takes the SCIM `externalId` as its value.

The review panel (`docs/m3/review-panel.md`, roadmap item 9) found that
the other modules of the suite identify persons by other means. Some use the
Keycloak user id, others the user name or the e-mail address. These change:
on a realm migration or re-import, on a rename, on a change of the mail
domain. A suite-wide audit trail, the shared inbox and the deputy record
(C1, C6) need one identifier that stays the same for the working life of a
person. The client accepted the panel on 2026-11-18.

Flow already reads the claim `person_id`. Two gaps remained:

- nothing checked that a person cannot change the own `person_id`. Whoever
  can do that can approve the own release;
- the format was not bounded.

## Decision

Amended on 2026-11-18 by decision of the client: the value is the Keycloak
user id, not an attribute that administration sets. The first version of
this ADR used an admin-only user attribute; see "Superseded first version"
below.

1. **Claim.** Every access token and ID token of a person in the suite
   carries the claim `person_id`. Its value is the Keycloak user id. It comes
   from a protocol mapper of type `oidc-usermodel-property-mapper` with the
   property `id`, in the client scope `person-id`. The scope is a default
   scope of the clients that sign persons in, never of service identities.
2. **Why the user id.** Nobody can change it: not the person, not an
   administrator. There is no attribute to declare, protect or fill.
3. **Format.** Flow still checks 1 to 255 printable ASCII characters
   without spaces or quotes; a user id fits. `flow-api` refuses a token that
   carries `person_id` and `client_id` together ("token is both person and
   service"): the property mapper would also fit a service account, and a
   service account must never count as a person.
4. **Check.** `flow-doctor --realm` reports an error when
   - no mapper puts the user id into `person_id`, or
   - any client or client scope fills `person_id` from anything else (an
     attribute, the user name). Those can be changed.

   `flow-idp setup` creates the scope `person-id` with the mapper and makes
   it a default scope of `flow` and of the clients in `default_scope_clients`.
   It removes no foreign mapper; the doctor names it.
5. **Directory.** The reconciliation with the IdP (ADR 0061) takes the user
   id as `person_id` and skips service accounts. With the source `scim`, the
   provisioning system must send the Keycloak user id as `externalId`.
6. **Service identities** carry no `person_id` (unchanged).
7. **Rest of the suite.** The core realm provides the scope and mapper for
   all suite clients (proposal CORE-P01). Flow does not change other
   repositories (B9).

## Accepted risk

- **Second account of a person.** A person with two Keycloak accounts has
  two user ids. Flow cannot see that both belong to one person, so the
  second account could approve the work of the first. SE-12 asks to refuse
  this. The client decided on 2026-11-18 that a person has only one account
  in the realm. This part of SE-12 is not enforced by Flow. Administration
  must not create a second account for a person.
- **Re-created accounts.** An account that is deleted and created again,
  or a realm import that does not keep user ids, gives the person a new
  id. Past runs, releases, bindings, deputies and audit entries stay with
  the old id. Bindings and designations then have to be set again. A realm
  migration must keep the user ids (export and import with users).

## Consequences

- **Positive:**
  - nothing to set up per person, and no attribute that anyone could change;
  - one identifier across modules;
  - a misconfigured realm is found by the doctor.
- **Negative:**
  - the risks above;
  - a change of the user federation (for example a new LDAP or Entra link)
    must keep the Keycloak users, or the persons get new ids.
- **Open:**
  - The suite chain specification (C1) derives its pseudonym from
    `person_id`. That specification is M4 (roadmap item 17).

## Superseded first version

The first version took `person_id` from an admin-only user attribute equal
to the SCIM `externalId` or a personnel number. That version could refuse a
second account of the same person, because administration gave both
accounts the same value. The client chose the user id instead (see above).

## References

- Specification: SE-12 b, part 3.3
- ADR 0042, ADR 0056, ADR 0061
- Review panel item 9, decision C1 and C6
