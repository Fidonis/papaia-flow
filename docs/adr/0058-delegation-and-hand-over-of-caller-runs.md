---
adr: 0058
title: Delegation and hand-over of caller runs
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

# ADR 0058: Delegation and hand-over of caller runs

> Amended by ADR 0205 on 2026-12-16: a deputy who authored the version or
> decided another slot is refused only while `approvals.four_eyes` is on.

## Context

SE-28 asks for delegation: limited in time (P-14, 90 days), to exactly one
person, never more than own rights, no chain, separation of duties kept, and
"X for Y" in the audit; data owners need a named deputy, and flow-admin can
name one but must not decide. SE-08 and G4-14 ask that a `caller` run waiting
in `needs_reauth` can be handed to another person, who continues with their
own token and rights. T-20 refuses a delegation beyond own rights and a
chain.

## Decision

- **Delegation record** (`flow_access.delegations`): delegator, deputy,
  folder, environment, end (at most 90 days, checked in code and by a
  constraint), reason, and the snapshot of the delegator's delegable realm
  roles at creation. One active delegation per delegator and environment.
  Created by the delegator, or by flow-admin (manage bindings on the folder)
  for a person with a designation (data owner, data protection officer);
  flow-admin never names itself. Ended by delegator, deputy or flow-admin.
  Creation and end are entries of the governance chain.
- **Own rights only**: a delegator needs a person binding on, above or below
  the folder, or a designation for it. In use, the reach is the delegator's
  *current* person bindings narrowed to the folder (a revoked binding ends
  the reach at once); group bindings are not delegated, because the group
  membership is only known from the delegator's own token.
- **Capability**: the deputy's own realm roles, intersected with the
  delegable roles (user, author, reviewer, operator) and with the snapshot
  (a delegation by flow-admin: reviewer only). A deputy never gets a role
  they do not hold themselves, and never one the delegator did not hold.
- **No chain**: a delegation passes own rights only, never received ones,
  and a principal acting for someone cannot create delegations.
- **Scope**: viewing workflows and run metadata, starting, editing drafts,
  release decisions, cancel, retry and review decisions. Never delegated:
  run payloads, administration, audit, break-glass
  (`FLOW-ACCESS-DELEGATION-SCOPE`).
- **Acting for someone** is explicit: `on_behalf_of` in the request; in M2
  only for release decisions (the data owner case of SE-28). The decision is
  stored with the holder of the slot as `person` and the deputy as `deputy`
  in the decision, the approval evidence and the chain. Separation of
  duties counts both: neither may be an author, and the deputy may not take
  a second slot in the same release.
- **Hand-over** (`flow_access.run_handovers`, `POST /runs/{id}/hand-over`):
  only a `caller` run in `needs_reauth`; by its current holder to another
  person, by a deputy of the holder to themselves (covered folder), or by
  flow-admin of the folder to anyone. The receiver continues with
  `reauth` using their own token; flow-api and flow-control both check that
  the person is the current holder. Every hand-over is a chain entry.
- **Export**: delegator, deputy-for, hand-over source and deputy are
  pseudonymised in the governance export like other persons.

## Consequences

- **Positive**: absences no longer block approvals or waiting runs; nobody
  gains more than both persons together allow; the audit shows who decided
  for whom.
- **Negative**: acting for someone exists only for release decisions in M2;
  other delegable actions follow when a task list exists (M3). The
  escalation "no deputy named" (SE-28) is visible as a pending slot, the
  notification to flow-admin comes with the notification channel.
