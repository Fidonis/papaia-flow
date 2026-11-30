---
adr: 0043
title: Enforcement of the access model in the API until releases with approval exist
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - api
supersedes: null
superseded_by: null
---

## Context

M1 checked only realm roles per API operation (ADR 0039) and let
`flow-deployer` and `flow-admin` activate a definition directly. M2 brings
the access model (ADR 0042) into every operation. Releases with approval
(SE-11, SE-12, SE-13; M2 WP5) are not built yet, but the API must not keep a
path that contradicts AR-37 ("the CI identity never approves") in the
meantime.

## Decision

1. **Every operation names an action** of the access model. The API checks
   the capability before the handler and the reach on the concrete object in
   the handler. Provider reads stay open to every `flow-*` role (installation
   information that authors need to build).
2. **Hidden or forbidden.** An object outside the caller's view answers
   `FLOW-API-NOT-FOUND` without detail. A visible object the caller may not
   act on answers the code of the reason (`FLOW-ACCESS-*`, 403) without
   detail. Listings show only visible entries and return `next_before` so
   paging continues past hidden entries.
3. **Activation until WP5.** Storing a draft needs `edit_draft`. Activating
   directly additionally needs `execute_promotion` in the folder, so only
   `flow-admin` (owner reach) can activate until releases with approval
   replace this path. `flow-deployer` submits drafts only. A workflow name
   that already lives in another folder needs `edit_draft` there too, so a
   name cannot be taken over from a folder out of reach.
4. **Runs record their starter** (`person_id`) and run mode. Manual starts
   and retries carry the caller's `person_id`; trigger and replay runs carry
   none (SE-05).
5. **Payloads (SE-17).** The starting person sees the payload of the own
   run; authors and reviewers in the folder get a redacted view (structure,
   types, sizes; SHA-256 only for texts of at least 32 characters, shorter
   values could be found by trying); everybody else gets none
   (`payload_view: withheld`). Error codes stay visible, error messages
   only with the full view. Event envelopes follow the same rule; a trigger
   event belongs to a service run without a person.
6. **Obligations not met yet give no payload.** The folder role `support`
   (SE-55) and break-glass (SE-27) need a recorded justification, a time
   limit and notices. Until WP10 records them, these rights give no payload.
7. **Bootstrap.** `FLOW_BOOTSTRAP_ADMIN` names the `person_id` of the first
   administrator; `flow-control` binds it as owner of `/` in every
   environment while no binding exists.
8. **Actors in audits** are the `person_id` where there is one, the token
   subject otherwise.

## Consequences

* The demos find their runs by metadata (run id after the deployment), not
  by text in the payload, because the administrator sees no payloads.
* WP5 replaces point 3: activation then follows the approval of a release.
* An installation from M1 has no bindings; until the bootstrap binding and
  further bindings exist, only reads of the provider catalogue work.
