---
adr: 0061
title: Joiner, mover and leaver with an internal SCIM endpoint and IdP reconciliation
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

# ADR 0061: Joiner, mover and leaver

## Context

SE-26 asks for an internal SCIM 2.0 endpoint with a rotatable key or mTLS,
a periodic reconciliation with the IdP, exactly one source of groups per
installation, and the effects of a lock within P-11 (15 min): sessions and
grants revoked, `owner` triggers paused, tasks to the deputy, delegations to
the leaver ended, a hand-over task for ownership, and a rotation task for
every secret the leaver knew (P-08). Acceptance: T-15, T-63 (SCIM without
key: 401).

Until now Flow knew persons only from their tokens: a lock in the IdP acted
when the token expired, and a group change (mover) as well.

## Decision

1. **Person directory in flow-control.** Schema `flow_directory` with persons
   (`person_id`, external id, user name, `active`), groups, memberships by
   group name and follow-up tasks. Only flow-control writes it; flow-api reads
   persons and memberships and may only close tasks (column grant).
2. **One source of groups** (`FLOW_DIRECTORY_SOURCE`):
   * `scim`: users and groups come from the SCIM endpoint. The SCIM
     `externalId` is the `person_id` of Flow and cannot change. Since ADR
     0069 (amended) this is the Keycloak user id of the person.
   * `idp`: flow-control reads users, `enabled` and group paths from the
     Keycloak admin API. `person_id` is the user id; service accounts are skipped
     (ADR 0069).
   Only the source activates a person or writes groups. The other side may
   only lock.
3. **Reconciliation in both modes.** flow-control lists the IdP every
   `FLOW_DIRECTORY_SYNC_S` (30 to 900 s; above P-11 it does not start).
   * A person disabled or gone in the IdP is locked, also when a SCIM call
     was lost.
   * An incomplete listing (any error) locks nobody.
   * The listing uses its own IdP client `flow-directory`, with its own key
     (ADR 0057). Its only role is `realm-management/view-users`, and it does
     not carry the marker role, so no workflow can run as this client.
     `flow-idp setup` creates it from a `[directory]` section;
     `flow-doctor --realm` reports more roles, the marker role or a shared
     key.
4. **Internal SCIM endpoint** (`FLOW_SCIM_PORT`, TLS with the server
   certificate of flow-control, in the internal network only):
   * Supports Users (create, get, filter `userName`/`externalId`, replace,
     patch `active`, delete) and Groups (create, get, filter `displayName`,
     replace, patch members, delete).
   * Bearer keys come from `FLOW_SCIM_KEYS`, one line `<kid> <sha256>` per
     key. Several lines allow a rotation without downtime, and the file is
     read again when it changes.
   * Without a valid key the answer is 401 (T-63). Delete is a lock: the
     entry stays.
5. **Lock on the next request.**
   * `AccessStore.principal` refuses a locked person, and flow-api answers
     `FLOW-API-UNAUTHENTICATED` (401).
   * A known person gets the groups of the directory instead of those of the
     token, so a mover acts on the next request.
6. **Effects once per lock** (control loop, every round):
   * subject tokens in custody are deleted, so `caller` runs go to
     `needs_reauth`;
   * delegations to the person end, and an active break-glass activation
     ends;
   * owner bindings and designations get a `hand_over_ownership` task;
   * every secret the person set gets a `rotate_secret` task.
   The lock is recorded as `person.locked` with the counts. Reactivation
   allows the effects of a later lock again. `flow access tasks` and
   `flow access task-done --note` list and close the tasks (flow-admin on
   `/`), and closing is recorded in the chain.
7. **Not in M2.**
   * Flow has no `owner` triggers (ADR 0011, fallback SE-39 d) and no task
     list before M3, so "pause owner triggers" and "tasks to the deputy" are
     empty.
   * Delegations *from* the leaver stay: the deputy acts for them until the
     hand-over.

## Consequences

* The SIEM export pseudonymises the object of `person.*` entries.
* A person unknown to the directory is checked by the token only, so the
  directory protects from the first reconciliation on.
* In a SCIM installation every person must also exist in the IdP, or the
  reconciliation locks them.
